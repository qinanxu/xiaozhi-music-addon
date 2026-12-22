#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""点歌服务入口：给 music_server 打上「原唱优先 + 不串歌」补丁，然后启动服务。

两件事：
1) 换掉打分函数 score()，让搜索结果里原唱（歌手本人）排前面：
       歌手就是原唱            +15
       歌手是原唱之一（合唱）   +8
       歌手不是原唱            -12
       歌名完全一致            +6
       歌名包含                +2
       歌名对不上              -15
       伴奏 / 纯音乐 / 无人声  -25
       翻唱 / DJ / 现场 / 版   -10
       括号里带「版」          -6
       完整时长（2 分钟以上）  +2
2) 包一层 resolve_song()：选出来的歌名跟用户点的对不上，就返回「没找到」，
   绝不拿别的歌顶替（以前点《夜曲》会放出《布拉格广场》就是这么来的）。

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


def _artist_tokens(name):
    return [t for t in _SPLIT_RE.split((name or "").lower()) if t]


def score(s, want_song, want_artist):
    """原唱优先：歌手对得上 = 原唱，权重最高；伴奏 / 翻唱类重罚。"""
    raw_title = s.get("name") or ""
    title = raw_title.lower()
    artists = " ".join(a.get("name", "") for a in (s.get("ar") or [])).lower()
    want_song = (want_song or "").strip().lower()
    want_artist = (want_artist or "").strip().lower()
    pts = 0

    # 歌手是不是原唱本人：判断「原唱」最可靠的信号
    if want_artist:
        if want_artist in artists:
            pts += 15
        elif artists and any(tok in artists for tok in _artist_tokens(want_artist)):
            pts += 8
        else:
            pts -= 12

    # 歌名匹配（对不上就重罚，别再拿同歌手的其它歌顶替）
    if want_song:
        if title == want_song:
            pts += 6
        elif want_song in title:
            pts += 2
        else:
            pts -= 15

    # 伴奏 / 翻唱 / 现场等非原唱版本
    if any(k in title for k in HARD_BAD):
        pts -= 25
    elif any(k in title for k in SOFT_BAD):
        pts -= 10
    if _VER_RE.search(raw_title):
        pts -= 6

    # 时长：完整原曲一般在 2 分钟以上
    dur = (s.get("dt") or 0) / 1000.0 or (s.get("duration") or 0) / 1000.0
    if 120 <= dur <= 420:
        pts += 2
    elif dur and dur < 60:
        pts -= 4
    return pts


_orig_resolve = ms.resolve_song


def resolve_song(song, artist):
    """歌名对不上就报「没找到」，绝不拿别的歌顶替。"""
    picked = _orig_resolve(song, artist)
    if not picked:
        return None
    want = (song or "").strip().lower()
    got = (picked.get("title") or "").strip().lower()
    if want and want not in got:
        print("[gate] 丢弃不相关结果：点《%s》却搜到 %s - %s" %
              (song, picked.get("artist"), picked.get("title")), flush=True)
        return None
    return picked


def main():
    ms.score = score
    ms.resolve_song = resolve_song
    print("[patch] 已启用「原唱优先 + 不串歌」", flush=True)
    if len(sys.argv) > 1:
        ms.PORT = int(sys.argv[1])
    ms.main()


if __name__ == "__main__":
    main()
