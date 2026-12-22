#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
小智音乐固件 - 点歌接口服务（Home Assistant 应用版）
对接 xiaozhi-esp32-music 的 /stream_pcm 协议，音源使用网易云音乐（匿名，免费）。

接口：
  GET /                     网页版测试面板（浏览器里直接点歌试听）
  GET /stream_pcm?song=歌名&artist=歌手
      -> {"title": .., "artist": .., "audio_url": "http://本机:8080/audio/<id>", "lyric_url": "http://本机:8080/lyric/<id>"}
  GET /audio/<id>   MP3 音频流（服务端代理，避免设备 UA 被 CDN 拒绝）
  GET /lyric/<id>   LRC 歌词文本
  GET /health       健康检查

启动： python music_server.py [端口]
依赖： pip install pyncm requests
"""
import html
import json
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import pyncm
from pyncm.apis import cloudsearch, track

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("MUSIC_PORT", "8080"))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"

_session_lock = threading.Lock()
_resolved = {}      # song_id -> (url, ts)
_cache = {}         # query -> (payload, ts)
_started = time.time()

# ---- 网易云登录态 ----------------------------------------------------------
# 三种来源，优先级从高到低：应用配置(phone/password) > music_u Cookie > 匿名
MUSIC_U = (os.environ.get("MUSIC_U") or "").strip()
LOGIN = {"logged_in": False, "nickname": "", "mode": "匿名", "need_relogin": False}
_session_ready = False


def _state_path(name):
    """/data 是 HA 给应用的持久目录（升级应用也不丢），拿不到才退回 /app"""
    for d in ("/data", "/app"):
        try:
            if os.path.isdir(d) and os.access(d, os.W_OK):
                return os.path.join(d, name)
        except Exception:
            pass
    return "/app/" + name


def _find_state(name):
    for d in ("/data", "/app"):
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def _read_cfg():
    """合并 /data/options.json（HA 应用配置）和 login.json 的账号信息"""
    cfg = {}
    paths = ["/data/options.json", _find_state("login.json") or "/data/login.json"]
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            continue
        for k in ("phone", "email", "password", "music_u"):
            v = d.get(k)
            if isinstance(v, str) and v.strip():
                cfg[k] = v.strip()
    return cfg


def _save_cookie():
    """把登录后拿到的 MUSIC_U 存到持久目录，重启后免登录"""
    global MUSIC_U
    try:
        mu = pyncm.GetCurrentSession().cookies.get("MUSIC_U")
        if mu:
            MUSIC_U = mu
            path = _state_path("music_u.txt")
            with open(path, "w", encoding="utf-8") as f:
                f.write(mu)
            print("[init] 已保存登录 Cookie 到 %s" % path)
    except Exception as e:
        print("[warn] save cookie:", e)


def _refresh_login_state():
    try:
        from pyncm.apis.login import GetCurrentLoginStatus
        r = GetCurrentLoginStatus()
        prof = (r.get("profile") or {}) if isinstance(r, dict) else {}
        LOGIN["nickname"] = prof.get("nickname") or ""
        LOGIN["logged_in"] = bool(prof.get("userId"))
    except Exception:
        LOGIN["logged_in"] = False
        LOGIN["nickname"] = ""
    LOGIN["mode"] = ("已登录：" + LOGIN["nickname"]) if LOGIN["logged_in"] else "匿名"
    return LOGIN["logged_in"]


def do_login(account, password):
    """用手机号/邮箱 + 密码登录，成功后复用登录态"""
    ensure_session()
    try:
        if account.isdigit() and len(account) >= 8:
            from pyncm.apis.login import LoginViaCellphone
            LoginViaCellphone(phone=account, password=password, ctcode=86)
        else:
            from pyncm.apis.login import LoginViaEmail
            LoginViaEmail(email=account, password=password)
        _save_cookie()
        ok = _refresh_login_state()
        # 登录态变了，之前按匿名缓存的歌和试听地址全部作废
        _cache.clear()
        _resolved.clear()
        if ok:
            LOGIN["need_relogin"] = False
            print("[init] 网易云登录成功：%s" % LOGIN["nickname"])
            return True, "登录成功"
        return False, "登录返回异常，请检查账号密码"
    except Exception as e:
        print("[warn] 登录失败:", e)
        _refresh_login_state()
        return False, "登录失败：%s" % e


def qr_new():
    """申请二维码登录令牌，返回 (unikey, 二维码里的链接, SVG 图)"""
    ensure_session()
    from pyncm.apis.login import LoginQrcodeUnikey, GetLoginQRCodeUrl
    r = LoginQrcodeUnikey()
    key = r.get("unikey") or (r.get("data") or {}).get("unikey")
    if not key:
        raise RuntimeError("申请二维码失败：%s" % r)
    url = GetLoginQRCodeUrl(key)
    svg = None
    try:
        import io
        import qrcode
        import qrcode.image.svg
        img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
        buf = io.BytesIO()
        img.save(buf)
        svg = buf.getvalue().decode("utf-8", "ignore")
    except Exception as e:
        print("[warn] 生成二维码图失败:", e)
    print("[qr] 已生成登录二维码 key=%s" % key)
    return key, url, svg


_qr_cache = {"key": "", "ts": 0.0, "svg": ""}
_qr_watching = set()


def qr_watch(key, tries=60, interval=3):
    """后台替这个 key 轮询扫码结果：这样直接打开 /qr.svg 扫码也能登录成功"""
    if not key or key in _qr_watching:
        return
    _qr_watching.add(key)

    def run():
        try:
            for _ in range(tries):
                r = qr_check(key)
                if r.get("code") in (800, 803) or not r.get("ok"):
                    return
                time.sleep(interval)
            print("[qr] 二维码等待超时，放弃：%s" % key)
        finally:
            _qr_watching.discard(key)

    threading.Thread(target=run, daemon=True).start()


def qr_cached(force=False):
    """二维码缓存：90 秒内复用同一张，方便把 /qr.svg 直接当图片用"""
    if not force and _qr_cache["svg"] and time.time() - _qr_cache["ts"] < 90:
        qr_watch(_qr_cache["key"])
        return _qr_cache["key"], _qr_cache["svg"]
    key, url, svg = qr_new()
    _qr_cache.update({"key": key, "ts": time.time(), "svg": svg or ""})
    qr_watch(key)
    return key, svg


def qr_check(key):
    """查扫码结果：800 过期 / 801 等待扫码 / 802 已扫码待确认 / 803 成功"""
    try:
        from pyncm.apis.login import LoginQrcodeCheck
        r = LoginQrcodeCheck(key)
        code = r.get("code")
        msg = {800: "二维码已过期，请刷新", 801: "等待手机扫码", 802: "已扫码，请在手机上确认",
               803: "登录成功"}.get(code, str(r.get("message") or code))
        if code == 803:
            _save_cookie()
            _cache.clear()
            _resolved.clear()
            LOGIN["need_relogin"] = False
            ok = _refresh_login_state()
            print("[qr] 扫码登录成功：%s" % LOGIN["nickname"])
            return {"ok": True, "code": 803, "message": "登录成功：" + (LOGIN["nickname"] or ""),
                    "nickname": LOGIN["nickname"], "mode": LOGIN["mode"], "logged_in": ok}
        return {"ok": True, "code": code, "message": msg, "logged_in": LOGIN["logged_in"]}
    except Exception as e:
        print("[warn] 查扫码状态失败:", e)
        return {"ok": False, "code": -1, "message": "查询失败：%s" % e}


def apply_cookie(mu):
    """直接粘贴 MUSIC_U Cookie 登录（绕开验证码最稳的方式）"""
    global MUSIC_U
    mu = (mu or "").strip()
    if "MUSIC_U=" in mu:
        mu = mu.split("MUSIC_U=", 1)[1].split(";")[0].strip()
    if len(mu) < 20:
        return False, "Cookie 看起来不对（太短）"
    old = MUSIC_U
    MUSIC_U = mu
    ensure_session(force=True)
    if not _refresh_login_state():
        # 验证失败要把原来的登录态还原，别把好的 Cookie 冲掉
        MUSIC_U = old
        ensure_session(force=True)
        _refresh_login_state()
        return False, "Cookie 无效或已过期，请重新复制"
    _save_cookie()
    _cache.clear()
    _resolved.clear()
    LOGIN["need_relogin"] = False
    print("[init] 用粘贴的 MUSIC_U 登录成功：%s" % LOGIN["nickname"])
    return True, "登录成功：" + (LOGIN["nickname"] or "")


def remember_account(account, password):
    """可选：把账号密码存到容器里，Cookie 过期时自动重登（明文存储，600 权限）"""
    try:
        d = {"password": password}
        if account.isdigit():
            d["phone"] = account
        else:
            d["email"] = account
        path = _state_path("login.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(d, f)
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
        print("[init] 已记住账号（%s），过期后会自动重登" % path)
        return True
    except Exception as e:
        print("[warn] 记住账号失败:", e)
        return False


def ensure_login_alive():
    """登录态掉了就续期，续不上就用记住的账号重登；都不行就标记需要重新登录"""
    if _refresh_login_state():
        return True
    if MUSIC_U:
        try:
            from pyncm.apis.login import LoginRefreshToken
            LoginRefreshToken()
            if _refresh_login_state():
                _save_cookie()
                print("[login] 登录态已续期")
                return True
        except Exception as e:
            print("[warn] 续期失败:", e)
    cfg = _read_cfg()
    ident = cfg.get("phone") or cfg.get("email")
    if ident and cfg.get("password"):
        ok, msg = do_login(ident, cfg["password"])
        if ok:
            print("[login] 已用记住的账号自动重新登录")
            return True
        print("[warn] 自动重登失败：%s" % msg)
    if MUSIC_U or ident:
        LOGIN["need_relogin"] = True
        LOGIN["mode"] = "登录已失效，请重新登录"
        print("[warn] 登录态失效，已退回匿名，请到面板重新登录")
    return False


def _login_watchdog(interval=6 * 3600):
    """每 6 小时检查一次登录态，别让它静默过期"""
    while True:
        time.sleep(interval)
        try:
            if not ensure_login_alive():
                _refresh_login_state()
                if LOGIN["need_relogin"]:
                    print("[warn] 登录态仍失效，等待重新登录")
            else:
                _save_cookie()
        except Exception as e:
            print("[warn] login watchdog:", e)


def apply_login():
    """启动时按配置准备登录态"""
    global MUSIC_U
    cfg = _read_cfg()
    if cfg.get("music_u"):
        MUSIC_U = cfg["music_u"]
    if not MUSIC_U:
        try:
            p = _find_state("music_u.txt")
            if p:
                with open(p, "r", encoding="utf-8") as f:
                    MUSIC_U = f.read().strip()
                if MUSIC_U:
                    print("[init] 已复用 %s 里的登录 Cookie" % p)
        except Exception:
            pass
    ensure_session()
    if MUSIC_U and _refresh_login_state():
        return True
    ident = cfg.get("phone") or cfg.get("email")
    pwd = cfg.get("password")
    if ident and pwd:
        ok, msg = do_login(ident, pwd)
        if ok:
            return True
        print("[warn] 配置里的账号登录失败，先用匿名模式：%s" % msg)
    _refresh_login_state()
    print("[init] 当前音源模式：%s" % LOGIN["mode"])
    return LOGIN["logged_in"]


def ensure_session(force=False):
    """只在没有会话时创建，避免每次点歌把登录态冲掉"""
    global _session_ready
    with _session_lock:
        if _session_ready and not force:
            return
        try:
            session = pyncm.CreateNewSession()
            if MUSIC_U:
                try:
                    session.cookies.set("MUSIC_U", MUSIC_U, domain=".music.163.com")
                except Exception as e:
                    print("[warn] set cookie:", e)
            pyncm.SetCurrentSession(session)
            _session_ready = True
        except Exception as e:
            print("[warn] session init:", e)


def _is_trial(item):
    """网易云对匿名用户/未购买用户只返回试听片段，靠 freeTrialInfo 判断"""
    return bool(item.get("freeTrialInfo"))


def _raw_track(song_id):
    """pyncm 拿不到 url 时的兜底：直接打网易云老接口（能拿到 30/45 秒试听片段）"""
    try:
        req = urllib.request.Request(
            "https://music.163.com/api/song/enhance/player/url",
            data=("ids=%%5B%d%%5D&br=128000" % song_id).encode(),
            headers={"User-Agent": UA,
                     "Content-Type": "application/x-www-form-urlencoded",
                     "Referer": "https://music.163.com/",
                     "Cookie": "os=pc; appver=2.9.7"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
        for it in data.get("data") or []:
            if it.get("url"):
                return it
    except Exception as e:
        print("[warn] raw url failed:", e)
    return None

# 明显不是原唱/不适合点播的关键词
BAD_WORDS = ("伴奏", "钢琴版", "翻唱", "cover", "remix", "dj", "纯音乐",
             "片段", "剪辑", "铃声", "karaoke", "instrumental", "抖音")


def score(s, want_song, want_artist):
    """原唱 + 歌名匹配优先，翻唱/伴奏类扣分"""
    title = (s.get("name") or "").lower()
    artists = " ".join(a.get("name", "") for a in (s.get("ar") or [])).lower()
    want_song = (want_song or "").strip().lower()
    want_artist = (want_artist or "").strip().lower()
    pts = 0
    if want_artist:
        if want_artist in artists:
            pts += 10          # 原唱（歌手对得上）权重拉高
        else:
            pts -= 6           # 别人唱的版本明显往后排
    if title == want_song:
        pts += 5
    elif want_song and want_song in title:
        pts += 1
    for k in BAD_WORDS:
        if k in title:
            pts -= 8
            break
    # 时长越长越可能是完整原曲，短片段再压一点
    dur = (s.get("dt") or 0) / 1000.0 or (s.get("duration") or 0) / 1000.0
    if dur >= 150:
        pts += 1
    elif dur and dur < 60:
        pts -= 2
    # 歌名里出现别的名字（比如 "夜曲 (Favor 翻唱)"）小幅扣分
    if want_song and want_song in title and len(title) - len(want_song) > 4:
        pts -= 1
    return pts


# 用来在排序里带上查询上下文
def resolve_song(song, artist):
    """按歌名/歌手搜到最合适的一首：歌手对得上就放这首（哪怕只有 30/45 秒试听），
    否则优先选能完整播放的版本。返回里带 duration 和 trial 标记。"""
    picks = []
    for query in [(song + " " + artist).strip(), song]:
        try:
            res = cloudsearch.GetSearchResult(query, stype=1, limit=10)
        except Exception as e:
            print("[warn] search failed:", e)
            continue
        songs = (res.get("result") or {}).get("songs") or []
        if not songs:
            continue
        ids = [s["id"] for s in songs]
        try:
            detail = track.GetTrackAudio(ids, bitrate=128000, encodeType="mp3")
        except Exception as e:
            print("[warn] url failed:", e)
            continue
        items = {}
        for item in detail.get("data") or []:
            if item.get("url"):
                items[item["id"]] = item

        # 批量接口对部分付费歌会返回空 url，对高分候选单独再问一次（常能拿到 30/45 秒试听）
        ranked = sorted(songs, key=lambda s: score(s, song, artist), reverse=True)
        for s in ranked[:3]:
            if s["id"] in items:
                continue
            try:
                one = track.GetTrackAudio([s["id"]], bitrate=128000, encodeType="mp3")
                for it in one.get("data") or []:
                    if it.get("url"):
                        items[it["id"]] = it
            except Exception as e:
                print("[warn] retry url failed:", e)
            if s["id"] not in items:
                it = _raw_track(s["id"])
                if it:
                    items[it["id"]] = it

        candidates = [s for s in ranked if s["id"] in items]
        if not candidates:
            continue
        # 先按歌名/歌手打分排序，再在能完整播放的里面挑最好的
        candidates.sort(key=lambda s: score(s, song, artist), reverse=True)
        best = candidates[0]
        item = items[best["id"]]
        artists = best.get("ar") or [{}]
        trial = _is_trial(item)
        print("[pick]%s %s - %s (id %s) %s" % (
            " [试听]" if trial else "",
            artists[0].get("name", "") if artists else "", best.get("name", ""), best["id"],
            ("%.0fs" % ((item.get("time") or 0) / 1000.0))))
        picked = {
            "id": best["id"],
            "title": best.get("name", ""),
            "artist": artists[0].get("name", "") if artists else "",
            "url": item["url"],
            "duration": int((item.get("time") or 0) / 1000),
            "trial": trial,
        }
        picks.append((score(best, song, artist), picked))

    if not picks:
        return None
    # 歌手对得上（>=10 分）最可信，哪怕只有试听片段也放这首原唱
    strong = [p for sc, p in picks if sc >= 10]
    if strong:
        return strong[0]
    # 否则优先能完整播放的版本，最后才退回试听
    full = [p for sc, p in picks if not p["trial"]]
    if full:
        return full[0]
    return picks[0][1]


def get_audio_url(song_id):
    hit = _resolved.get(song_id)
    if hit and time.time() - hit[1] < 900:
        return hit[0]
    try:
        detail = track.GetTrackAudio([song_id], bitrate=128000, encodeType="mp3")
        for item in detail.get("data") or []:
            if item.get("url"):
                _resolved[song_id] = (item["url"], time.time())
                return item["url"]
    except Exception as e:
        print("[warn] refresh url failed:", e)
    return None


def get_lyric(song_id):
    try:
        data = track.GetTrackLyrics(song_id)
        lrc = (data.get("lrc") or {}).get("lyric") or ""
        if lrc.strip():
            return lrc
    except Exception as e:
        print("[warn] lyric failed:", e)
    return "[00:00.00] 暂无歌词\n"


INDEX_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>小智音乐接口</title>
<style>
body{font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;background:#0f1115;color:#e8edf5;
     margin:0;padding:28px;display:flex;justify-content:center}
.card{width:100%;max-width:560px;background:#171a21;border:1px solid #262b36;border-radius:16px;padding:22px}
h1{font-size:19px;margin:0 0 4px}.sub{color:#8b94a7;font-size:13px;margin-bottom:18px}
.row{display:flex;gap:8px;margin-bottom:10px}
input{flex:1;background:#0f1219;border:1px solid #2b3140;color:#e8edf5;border-radius:10px;padding:11px 13px;font-size:15px}
input:focus{outline:none;border-color:#4c8dff}
button{background:#4c8dff;border:0;color:#fff;border-radius:10px;padding:11px 18px;font-size:15px;cursor:pointer}
button:active{opacity:.8}
#out{margin-top:16px;font-size:14px;line-height:1.7;color:#b9c2d4;word-break:break-all}
audio{width:100%;margin-top:12px}
.ok{color:#5ad19a}.err{color:#ff7b7b}
code{background:#0f1219;padding:2px 6px;border-radius:6px;font-size:12px}
</style></head><body>
<div class="card">
  <h1>🎵 小智音乐接口</h1>
  <div class="sub">服务运行中 · 端口 """ + str(PORT) + """ · 设备地址 <code>http://本机IP:""" + str(PORT) + """</code></div>
  <div class="row"><input id="song" placeholder="歌名，如 夜曲"" onkeydown="if(event.key==='Enter')go()"></div>
  <div class="row"><input id="artist" placeholder="歌手（可留空），如 周杰伦" onkeydown="if(event.key==='Enter')go()"></div>
  <div class="row"><button onclick="go()">搜歌试听</button></div>
  <audio id="au" controls></audio>
  <div id="out"></div>
  <div class="sub" style="margin:22px 0 8px;border-top:1px solid #262b36;padding-top:16px">
    网易云账号：<span id="mode">读取中…</span>
  </div>
  <div class="row"><button onclick="qrLogin()">扫码登录网易云（手机 App 扫一下就行）</button></div>
  <div id="qwrap" style="display:none;text-align:center;margin:10px 0">
    <div id="qimg" style="background:#fff;display:inline-block;padding:8px;border-radius:8px;width:200px;height:200px"></div>
    <div id="qtip" style="font-size:13px;color:#8b94a7;margin-top:6px"></div>
  </div>
  <div id="lout" style="font-size:14px;color:#b9c2d4"></div>
  <details style="margin-top:14px">
    <summary style="font-size:13px;color:#8b94a7;cursor:pointer">备用方式（一般用不到）</summary>
    <div class="sub" style="margin:12px 0 6px;font-size:13px;color:#8b94a7">粘贴 MUSIC_U：浏览器登录 music.163.com → F12 → Application → Cookies → 复制 MUSIC_U</div>
    <div class="row"><input id="mu" placeholder="MUSIC_U=..." onkeydown="if(event.key==='Enter')cookieLogin()"></div>
    <div class="row"><button onclick="cookieLogin()">用 Cookie 登录</button></div>
    <div class="sub" style="margin:14px 0 6px;font-size:13px;color:#8b94a7">手机号 + 密码（网易云常弹人机验证，多数会失败）</div>
    <div class="row"><input id="acc" placeholder="手机号或邮箱" autocomplete="username"></div>
    <div class="row"><input id="pwd" type="password" placeholder="密码" autocomplete="current-password"
         onkeydown="if(event.key==='Enter')login()"></div>
    <div class="row" style="align-items:center;font-size:13px;color:#8b94a7">
      <label><input type="checkbox" id="rem" style="width:auto;margin-right:6px">记住账号（仅密码登录成功时有用）</label>
    </div>
    <div class="row"><button onclick="login()">用密码登录</button></div>
  </details>
</div>
<script>
async function loadMode(){
  try{
    const r=await fetch('/health');const j=await r.json();
    document.getElementById('mode').textContent=(j.mode||'匿名')+(j.need_relogin?'（登录已过期，请重新登录）':'');
  }catch(e){}
}
async function login(){
  const acc=document.getElementById('acc').value.trim();
  const pwd=document.getElementById('pwd').value;
  const out=document.getElementById('lout');
  if(!acc||!pwd){out.innerHTML='<span class="err">账号密码都要填</span>';return;}
  out.textContent='登录中…';
  try{
    const r=await fetch('/login',{method:'POST',
      headers:{'Content-Type':'application/x-www-form-urlencoded'},
      body:'account='+encodeURIComponent(acc)+'&password='+encodeURIComponent(pwd)
         +'&remember='+(document.getElementById('rem').checked?'1':'0')});
    const j=await r.json();
    out.innerHTML=j.ok?'<span class="ok">✓ '+j.message+'（'+j.nickname+'）</span>'
                      :'<span class="err">'+j.message+'</span>';
    document.getElementById('pwd').value='';
    loadMode();
  }catch(e){out.innerHTML='<span class="err">请求失败：'+e+'</span>';}
}
loadMode();
async function qrLogin(){
  const out=document.getElementById('lout');
  const wrap=document.getElementById('qwrap');
  const tip=document.getElementById('qtip');
  out.textContent='申请二维码…';
  try{
    const r=await fetch('/qr');const j=await r.json();
    if(!j.ok){out.innerHTML='<span class="err">'+j.message+'</span>';return;}
    out.textContent='';
    wrap.style.display='block';
    document.getElementById('qimg').innerHTML=j.svg||'';
    tip.textContent='用手机网易云 App 扫码 → 手机上点确认';
    const key=j.key;
    const timer=setInterval(async()=>{
      try{
        const c=await (await fetch('/qr/check?key='+encodeURIComponent(key))).json();
        if(c.code===803){
          clearInterval(timer);
          wrap.style.display='none';
          out.innerHTML='<span class="ok">✓ '+c.message+'</span>';
          loadMode();
        }else if(c.code===802){tip.textContent='已扫码，请在手机点「确认登录」';}
        else if(c.code===800){clearInterval(timer);tip.textContent='二维码过期了，再点一次按钮';}
        else if(c.message){tip.textContent=c.message;}
      }catch(e){}
    },2500);
    setTimeout(()=>clearInterval(timer),180000);
  }catch(e){out.innerHTML='<span class="err">请求失败：'+e+'</span>';}
}
async function cookieLogin(){
  const mu=document.getElementById('mu').value.trim();
  const out=document.getElementById('lout');
  if(!mu){out.innerHTML='<span class="err">先粘贴 Cookie</span>';return;}
  out.textContent='校验中…';
  try{
    const j=await (await fetch('/cookie',{method:'POST',
      headers:{'Content-Type':'application/x-www-form-urlencoded'},
      body:'music_u='+encodeURIComponent(mu)})).json();
    out.innerHTML=j.ok?'<span class="ok">✓ '+j.message+'</span>':'<span class="err">'+j.message+'</span>';
    if(j.ok){document.getElementById('mu').value='';loadMode();}
  }catch(e){out.innerHTML='<span class="err">请求失败：'+e+'</span>';}
}
async function go(){
  const song=document.getElementById('song').value.trim();
  const artist=document.getElementById('artist').value.trim();
  const out=document.getElementById('out');
  if(!song){out.innerHTML='<span class="err">先填歌名</span>';return;}
  out.innerHTML='查询中…';
  try{
    const r=await fetch('/stream_pcm?song='+encodeURIComponent(song)+'&artist='+encodeURIComponent(artist));
    const j=await r.json();
    if(j.error){out.innerHTML='<span class="err">没找到：'+j.error+'</span>';return;}
    const tip = j.trial ? ' <span class="err">（只有 '+j.duration+' 秒试听片段）</span>'
                        : ' <span class="ok">（'+Math.floor((j.duration||0)/60)+':'+('0'+((j.duration||0)%60)).slice(-2)+'）</span>';
    out.innerHTML='<span class="ok">✓ '+j.artist+' - '+j.title+'</span>'+tip+'<br><code>'+j.audio_url+'</code>';
    document.getElementById('au').src=j.audio_url;
  }catch(e){out.innerHTML='<span class="err">请求失败：'+e+'</span>';}
}
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "XiaoZhiMusic/1.1"

    def log_message(self, fmt, *args):
        print("[%s] %s" % (time.strftime("%H:%M:%S"), fmt % args))

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _text(self, text, code=200, ctype="text/plain; charset=utf-8"):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _host(self):
        host = self.headers.get("Host") or ("127.0.0.1:%d" % PORT)
        return "http://" + host

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            return self._text(INDEX_HTML, ctype="text/html; charset=utf-8")

        if path == "/health":
            return self._json({"ok": True, "port": PORT, "uptime": int(time.time() - _started),
                               "login": LOGIN["logged_in"], "nickname": LOGIN["nickname"],
                               "mode": LOGIN["mode"], "need_relogin": LOGIN["need_relogin"]})

        if path == "/qr":
            try:
                key, url, svg = qr_new()
                qr_watch(key)
                return self._json({"ok": True, "key": key, "url": url, "svg": svg})
            except Exception as e:
                return self._json({"ok": False, "message": "生成二维码失败：%s" % e})

        if path == "/qr.svg":
            try:
                key, svg = qr_cached(qs.get("fresh") == ["1"])
                if not svg:
                    return self._json({"ok": False, "message": "生成二维码失败（缺少 qrcode 库）"}, 500)
                return self._text(svg, ctype="image/svg+xml")
            except Exception as e:
                return self._json({"ok": False, "message": "生成二维码失败：%s" % e}, 500)

        if path == "/qr/check":
            key = (qs.get("key") or [""])[0]
            if not key:
                return self._json({"ok": False, "message": "缺少 key"}, 400)
            return self._json(qr_check(key))

        if path == "/stream_pcm":
            song = (qs.get("song") or [""])[0].strip()
            artist = (qs.get("artist") or [""])[0].strip()
            if not song:
                return self._json({"error": "song required"}, 400)
            key = song + "|" + artist
            hit = _cache.get(key)
            if hit and time.time() - hit[1] < 600:
                payload = dict(hit[0])
                payload["audio_url"] = self._host() + "/audio/%s" % payload["id"]
                payload["lyric_url"] = self._host() + "/lyric/%s" % payload["id"]
                print("[hit] %s -> %s - %s" % (key, payload["artist"], payload["title"]))
                return self._json(payload)

            ensure_session()
            found = resolve_song(song, artist)
            if not found:
                print("[miss] %s" % key)
                return self._json({"error": "song not found", "song": song}, 404)

            _resolved[found["id"]] = (found["url"], time.time())
            payload = {
                "id": found["id"],
                "title": found["title"],
                "artist": found["artist"],
                "audio_url": self._host() + "/audio/%s" % found["id"],
                "lyric_url": self._host() + "/lyric/%s" % found["id"],
                "duration": found.get("duration") or 0,
                "trial": bool(found.get("trial")),
            }
            _cache[key] = (payload, time.time())
            print("[ok] %s -> %s - %s" % (key, payload["artist"], payload["title"]))
            return self._json(payload)

        if path.startswith("/audio/"):
            try:
                song_id = int(path.rsplit("/", 1)[-1])
            except ValueError:
                return self._json({"error": "bad id"}, 400)
            url = get_audio_url(song_id)
            if not url:
                return self._json({"error": "no url"}, 404)
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*",
                                                       "Referer": "https://music.163.com/"})
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/mpeg")
                    self.send_header("Accept-Ranges", "none")
                    length = resp.headers.get("Content-Length")
                    if length:
                        self.send_header("Content-Length", length)
                    self.end_headers()
                    sent = 0
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        sent += len(chunk)
                    if length and sent != int(length):
                        print("[warn] audio 传输不完整 id=%s: %d/%s" % (song_id, sent, length))
                    else:
                        print("[audio] id=%s 已发送 %.2f MB" % (song_id, sent / 1048576.0))
            except Exception as e:
                print("[warn] audio proxy failed:", e)
            return

        if path.startswith("/lyric/"):
            try:
                song_id = int(path.rsplit("/", 1)[-1])
            except ValueError:
                return self._json({"error": "bad id"}, 400)
            return self._text(get_lyric(song_id))

        return self._json({"error": "not found", "path": path}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path not in ("/login", "/cookie"):
            return self._json({"error": "not found", "path": parsed.path}, 404)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "ignore") if length else ""
        form = parse_qs(raw)
        if parsed.path == "/cookie":
            ok, msg = apply_cookie((form.get("music_u") or [""])[0])
            return self._json({"ok": ok, "message": msg, "nickname": LOGIN["nickname"],
                               "mode": LOGIN["mode"], "need_relogin": LOGIN["need_relogin"]},
                              200 if ok else 400)
        account = (form.get("account") or [""])[0].strip()
        password = (form.get("password") or [""])[0]
        remember = (form.get("remember") or [""])[0] == "1"
        if not account or not password:
            return self._json({"ok": False, "message": "账号和密码都要填"}, 400)
        ok, msg = do_login(account, password)
        if ok and remember:
            remember_account(account, password)
            msg = "登录成功，已记住账号（过期自动重登）"
        return self._json({"ok": ok, "message": msg, "nickname": LOGIN["nickname"],
                           "mode": LOGIN["mode"], "need_relogin": LOGIN["need_relogin"]})


def main():
    apply_login()
    ensure_session()
    threading.Thread(target=_login_watchdog, daemon=True).start()
    print("[init] 登录守护线程已启动（每 6 小时校验一次）", flush=True)
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print("小智音乐接口服务已启动: http://0.0.0.0:%d" % PORT, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()