#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""点歌服务入口：给 music_server 打上「原唱优先 + 不串歌」补丁，然后启动服务。

三件事：
1) score()：歌手是原唱 +15 / 不是 -12，歌名对不上 -15，伴奏 -25，翻唱/现场 -10
2) resolve_song()：自己重写选歌流程
   - 先用「歌名 + 歌手」搜，搜不到再只用「歌名」搜（歌手名写法千奇百怪，SHE / S.H.E 不能认死）
   - 候选里只留歌名对得上的，伴奏/纯音乐直接剔掉
   - 歌名对不上就返回「没找到」，绝不拿别的歌顶替（以前点《夜曲》会放《布拉格广场》）
3) 歌手名做归一化比较（去掉空格、点、& 等），SHE 与 S.H.E 视为同一人

music_server 内部所有排序都走模块级的 score / resolve_song，这里替换即可。
"""
import re
import sys

import music_server as ms

# 明显不是原唱 / 不适合点播的词：HARD 重罚，SOFT 轻罚
HARD_BAD = ("伴奏", "纯音乐", "无人声", "instrumental", "off vocal", "karaoke",
            "卡拉ok", "钢琴曲", "纯享", "八音盒", "口琴", "古筝", "吉他弹唱")
SOFT_BAD = ("翻唱", "cover", "翻自", "remix", "dj", "抖音", "片段", "剪辑", "铃声",
            "钢琴版", "吉他版", "小提琴", "尤克里里", "阿卡贝拉", "清唱", "和声",
            "童声", "女声版", "男声版", "升调", "降调", "慢摇", "8d", "环绕",
            "串烧", "联唱", "demo", "填词", "改编", "现场", "live", "演唱会",
            "mtv", "1小时", "合唱", "对唱", "少儿", "蒙面", "我想和你唱")

_VER_RE = re.compile(r"[（(][^）)]{0,12}版")
_SPLIT_RE = re.compile(r"[&,，、/;；\s]+")
_NORM_RE = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")


def _artist_tokens(name):
    return [t for t in _SPLIT_RE.split((name or "").lower()) if t]


def _norm(text):
    """归一化：小写、去掉空格/点/符号/& —— 让 S.H.E 与 SHE、SHE&飞轮海 能对上"""
    return _NORM_RE.sub("", (text or "").lower())


def _artist_match(artists, want_artist):
    a, w = _norm(artists), _norm(want_artist)
    if not w:
        return False
    if w in a:
        return True
    for tok in _artist_tokens(want_artist):
        t = _norm(tok)
        if len(t) >= 2 and t in a:
            return True
    return False


def score(s, want_song, want_artist):
    """原唱优先：歌手对得上 = 原唱，权重最高；伴奏 / 翻唱类重罚。"""
    raw_title = s.get("name") or ""
    title = raw_title.lower()
    artists = " ".join(a.get("name", "") for a in (s.get("ar") or []))
    want_song = (want_song or "").strip().lower()
    pts = 0

    if want_artist:
        if _artist_match(artists, want_artist):
            pts += 15
        else:
            pts -= 12

    if want_song:
        if title.strip() == want_song:
            pts += 6
        elif want_song in title:
            pts += 2
        else:
            pts -= 15

    if any(k in title for k in HARD_BAD):
        pts -= 25
    elif any(k in title for k in SOFT_BAD):
        pts -= 10
    if _VER_RE.search(raw_title):
        pts -= 6

    dur = (s.get("dt") or 0) / 1000.0 or (s.get("duration") or 0) / 1000.0
    if 120 <= dur <= 420:
        pts += 2
    elif dur and dur < 60:
        pts -= 4
    return pts


_orig_resolve = ms.resolve_song


def resolve_song(song, artist):
    """按歌名挑一首能放的：歌名对不上的全部丢弃，宁可不放也不放错。"""
    song = (song or "").strip()
    if not song:
        return _orig_resolve(song, artist)

    want = _norm(song)
    queries = []
    if artist:
        queries.append((song + " " + artist).strip())
    queries.append(song)

    best = None
    for query in queries:
        try:
            res = ms.cloudsearch.GetSearchResult(query, stype=1, limit=15)
        except Exception as e:
            print("[warn] search failed: %s" % e, flush=True)
            continue
        songs = (res.get("result") or {}).get("songs") or []
        # 只留歌名对得上、且不是伴奏/纯音乐的
        pool = [s for s in songs
                if want in _norm(s.get("name") or "")
                and not any(k in (s.get("name") or "").lower() for k in HARD_BAD)]
        if not pool:
            continue

        items = {}
        try:
            detail = ms.track.GetTrackAudio([s["id"] for s in pool], bitrate=128000, encodeType="mp3")
            for item in detail.get("data") or []:
                if item.get("url"):
                    items[item["id"]] = item
        except Exception as e:
            print("[warn] url failed: %s" % e, flush=True)

        pool.sort(key=lambda s: score(s, song, artist), reverse=True)
        # 高分的几首单独再问一次（批量接口对部分歌返回空 url，单曲接口常能拿到试听片段）
        for s in pool[:3]:
            if s["id"] in items:
                continue
            try:
                one = ms.track.GetTrackAudio([s["id"]], bitrate=128000, encodeType="mp3")
                for it in one.get("data") or []:
                    if it.get("url"):
                        items[it["id"]] = it
            except Exception:
                pass
            if s["id"] not in items:
                it = ms._raw_track(s["id"])
                if it:
                    items[it["id"]] = it

        for s in pool:
            if s["id"] not in items:
                continue
            pts = score(s, song, artist)
            if best is None or pts > best[0]:
                best = (pts, s, items[s["id"]])

    if not best:
        print("[miss] 没有歌名对得上的可播版本：%s / %s" % (song, artist), flush=True)
        return None

    pts, s, item = best
    artists = s.get("ar") or [{}]
    trial = ms._is_trial(item)
    picked = {
        "id": s["id"],
        "title": s.get("name", ""),
        "artist": artists[0].get("name", "") if artists else "",
        "url": item["url"],
        "duration": int((item.get("time") or 0) / 1000.0),
        "trial": trial,
    }
    print("[pick]%s %s - %s (id %s, %d 分)" % (
        " [试听]" if trial else "", picked["artist"], picked["title"], picked["id"], pts), flush=True)
    return picked


def main():
    ms.score = score
    ms.resolve_song = resolve_song
    print("[patch] 已启用「原唱优先 + 不串歌 + 歌手名归一化」", flush=True)
    if len(sys.argv) > 1:
        ms.PORT = int(sys.argv[1])
    ms.main()


if __name__ == "__main__":
    main()
