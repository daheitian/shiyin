#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""见室听写 · 链接转写后端（仅标准库）
- 静态托管 index.html / sw.js
- GET /api/resolve?url=...   解析链接 → 音频直链 + 标题
- GET /api/audio?url=...     代理音频字节（流式转发，不落盘）
- GET /api/page?url=...      抓取网页 HTML（供前端本地提取文章正文做剪藏）
- GET /api/x?url=...         抓取 X（Twitter）推文 / 长文（走 api.fxtwitter.com，未登录可用）
转写仍发生在浏览器本地（tinyasr WASM），服务端只做解析与中转。
"""
import http.server
import hashlib
import html
import ipaddress
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import yt_dlp  # 可选依赖：视频平台（B站/YouTube 等）解析
except Exception:
    yt_dlp = None

ROOT = os.path.dirname(os.path.abspath(__file__))
LOCAL_ASSETS = os.path.join(ROOT, "assets")   # 随应用分发的引擎/语言包静态文件（优先命中）
PORT = int(os.environ.get("PORT", "8000"))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
AUDIO_EXT = (".mp3", ".m4a", ".m4b", ".aac", ".wav", ".ogg", ".oga", ".opus",
             ".flac", ".mp4", ".m4v", ".mov", ".webm", ".mkv", ".mpga")
MAX_HTML = 3 * 1024 * 1024
# 显式绕开系统代理（Windows 注册表里的失效代理会让 urllib 全部超时）
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _is_private_ip(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return (a.is_private or a.is_loopback or a.is_link_local or a.is_reserved
            or a.is_multicast or a.is_unspecified)


def safe_url(u):
    try:
        p = urllib.parse.urlparse(u)
    except Exception:
        return False
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    host = p.hostname
    if host == "localhost" or host.endswith(".local"):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:
        return False
    if not infos:
        return False
    # 只要存在一个公网可达地址就放行。部分 DNS 会为同一域名混入异常的 AAAA 记录
    # （如 2001::1，被 ipaddress 判为 private），不能因此把整个域名误杀。
    return any(not _is_private_ip(info[4][0]) for info in infos)


def _req(url, extra=None):
    h = {"User-Agent": UA, "Accept": "*/*",
         "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    if extra:
        h.update(extra)
    return urllib.request.Request(url, headers=h)


TAG_RE = re.compile(r"<(meta|audio|source|link|enclosure)\b([^>]*)>", re.I | re.S)
ATTR_RE = re.compile(r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


def _attrs(s):
    out = {}
    for m in ATTR_RE.finditer(s):
        out[m.group(1).lower()] = html.unescape(m.group(2) if m.group(2) is not None else m.group(3))
    return out


def _clean(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def extract_audio(text, base):
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    if m:
        title = _clean(m.group(1))
    first = None
    for tag in TAG_RE.finditer(text):
        name = tag.group(1).lower()
        a = _attrs(tag.group(2))
        cand = None
        if name == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key in ("og:title", "twitter:title") and a.get("content"):
                title = _clean(a["content"]) or title
            elif key in ("og:audio", "og:audio:url", "twitter:player:stream"):
                cand = a.get("content")
        elif name == "audio":
            cand = a.get("src")
        elif name == "source":
            cand = a.get("src")
        elif name == "link":
            if "enclosure" in (a.get("rel") or "").lower():
                cand = a.get("href")
        elif name == "enclosure":
            cand = a.get("url")
        if cand:
            u = urllib.parse.urljoin(base, cand.strip())
            if safe_url(u):
                if first is None:
                    first = u
                # og:audio 命中直接采用；否则记录第一个候选
                if name == "meta":
                    return u, title
    if first:
        return first, title
    for m in re.finditer(r'"contentUrl"\s*:\s*"([^"]+)"', text):
        u = urllib.parse.urljoin(base, m.group(1).replace("\\/", "/"))
        if safe_url(u):
            return u, title
    for m in re.finditer(
        r'https?://[^\s"\'<>\\]+?\.(?:mp3|m4a|m4b|aac|wav|ogg|oga|opus|flac|mp4|m4v|webm|mkv)(?:\?[^\s"\'<>]*)?',
        text, re.I):
        u = m.group(0).replace("&amp;", "&")
        if safe_url(u):
            return u, title
    return None, title


def _ok(audio_url, name, ctype):
    q = urllib.parse.urlencode({"url": audio_url})
    return {"ok": True, "stream": "/api/audio?" + q,
            "name": (name or "链接音频")[:80], "type": ctype or "audio/mpeg",
            "source": audio_url}


# ---------- 同源资源代理：把官方 CDN 的引擎 / 模型 / 语言包缓存到服务端 ----------
CDN_ORIGIN = "https://dkaraush.github.io/tinyasr/"
CDN_CACHE = os.path.join(tempfile.gettempdir(), "shiyin-cdn")
CDN_ALLOW_RE = re.compile(r"^(web/tinyasr(-relaxed)?\.wasm|web/rnnoise-sync\.js|proof/[A-Za-z0-9_.\-]+\.(js|aff|dic)|diar/[A-Za-z0-9_.\-]+\.(js|mjs|wasm|onnx)|models/[A-Za-z0-9_.\-]+\.(gz|onnx|tpar|bin|tzf))$")


CDN_UPSTREAMS = (
    CDN_ORIGIN,
    "https://raw.githubusercontent.com/dkaraush/tinyasr/main/",
    "https://cdn.jsdelivr.net/gh/dkaraush/tinyasr@main/",
)
_cdn_locks = {}
_cdn_locks_guard = threading.Lock()


def cdn_lock_for(rel):
    with _cdn_locks_guard:
        lk = _cdn_locks.get(rel)
        if lk is None:
            lk = threading.Lock()
            _cdn_locks[rel] = lk
        return lk


def cdn_open_upstream(rel):
    """依次尝试官方 Pages、GitHub Raw、jsDelivr，返回第一个可用的响应流。"""
    last = None
    for base in CDN_UPSTREAMS:
        try:
            r = OPENER.open(_req(base + rel), timeout=90)
            if r.status == 200:
                return r
            try:
                r.close()
            except Exception:
                pass
        except Exception as e:
            last = e
    raise last or IOError("upstream unavailable")


# 视频/音频平台域名：优先交给 yt-dlp 解析
PLATFORM_HOSTS = (
    "youtube.com", "youtu.be", "bilibili.com", "b23.tv", "soundcloud.com",
    "vimeo.com", "twitter.com", "x.com", "tiktok.com", "douyin.com",
    "instagram.com", "facebook.com", "twitch.tv", "dailymotion.com",
    "weibo.com", "ixigua.com", "music.163.com", "ted.com", "nicovideo.jp",
)
# yt-dlp 解析出的音频流常需 Referer / UA 等请求头才能下载：按 url 哈希暂存
STREAM_HEADERS = {}


def _remember_headers(url, headers):
    if not headers:
        return
    if len(STREAM_HEADERS) > 256:
        STREAM_HEADERS.clear()
    clean = {k: v for k, v in headers.items()
             if isinstance(k, str) and isinstance(v, str) and k.lower() != "range"}
    if clean:
        STREAM_HEADERS[hashlib.sha1(url.encode("utf-8")).hexdigest()] = clean


def _is_platform(host):
    host = (host or "").lower()
    return any(host == d or host.endswith("." + d) for d in PLATFORM_HOSTS)


# B站对无 cookie 的机房 IP 常返回 412：先向官方 finger/spi 取 buvid 凭证
_BILI_COOKIE = {"val": "", "ts": 0.0}


def _bili_cookie_header():
    now = time.time()
    if _BILI_COOKIE["val"] and now - _BILI_COOKIE["ts"] < 3600:
        return _BILI_COOKIE["val"]
    try:
        r = OPENER.open(_req("https://api.bilibili.com/x/frontend/finger/spi",
                             {"Referer": "https://www.bilibili.com/",
                              "Origin": "https://www.bilibili.com"}), timeout=15)
        data = json.loads(r.read().decode("utf-8", "ignore"))
        d = data.get("data") or {}
        parts = []
        if d.get("b_3"):
            parts.append("buvid3=" + str(d["b_3"]))
        if d.get("b_4"):
            parts.append("buvid4=" + str(d["b_4"]))
        val = "; ".join(parts)
        if val:
            _BILI_COOKIE.update(val=val, ts=now)
        return val
    except Exception:
        return ""


def _ytdlp_resolve(url):
    """用 yt-dlp 解析视频平台链接；返回 None 表示该链接不归 yt-dlp 管（交给通用逻辑）。"""
    if yt_dlp is None:
        return {"ok": False, "error": "该站点需要 yt-dlp 解析，但服务端未安装（pip install yt-dlp）"}
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 1,
        "format": "bestaudio[ext=m4a]/bestaudio/best",
        "nocheckcertificate": True,
        "extract_flat": False,
    }
    # 没有代理环境变量时强制直连，绕开 Windows 注册表里可能失效的系统代理
    if not any(os.environ.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")):
        opts["proxy"] = ""
    host0 = (urllib.parse.urlparse(url).hostname or "").lower()
    if any(h in host0 for h in ("bilibili.com", "b23.tv", "bili2233.cn")):
        ck = _bili_cookie_header()
        hdrs = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
        if ck:
            hdrs["Cookie"] = ck
        opts["http_headers"] = hdrs
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).strip()
        if "Unsupported URL" in msg:
            return None
        low = msg.lower()
        if ("youtube" in low or "youtu.be" in low) and any(k in low for k in (
                "api page", "bad gateway", "timed out", "connection", "ssl",
                "unable to download", "failed to resolve", "not a bot", "confirm you")):
            return {"ok": False,
                    "error": "服务器所在网络无法访问 YouTube（到 Google 不通）。"
                             "可先在其他设备把音频下载成文件，再拖入本页转写。"}
        if any(k in low for k in ("timed out", "bad gateway", "connection reset")):
            return {"ok": False, "error": "视频站点解析超时：服务器访问该站点过慢或不可达"}
        return {"ok": False, "error": "视频站点解析失败：" + msg[:140]}
    if not info:
        return None
    if info.get("_type") == "playlist":
        entries = [x for x in (info.get("entries") or []) if x]
        if not entries:
            return {"ok": False, "error": "播放列表为空"}
        info = entries[0]
    stream = info.get("url")
    fmt = None
    if info.get("format_id"):
        for f in (info.get("formats") or []):
            if f.get("format_id") == info.get("format_id"):
                fmt = f
                break
    if not stream:
        for f in (info.get("requested_formats") or []) + (info.get("formats") or []):
            if f.get("url") and f.get("acodec") not in (None, "none"):
                stream = f["url"]
                fmt = f
                break
    if not stream:
        return {"ok": False, "error": "未解析到可下载的音频流"}
    hdrs = {}
    if isinstance(info.get("http_headers"), dict):
        hdrs.update(info["http_headers"])
    if isinstance(info.get("headers"), dict):
        hdrs.update(info["headers"])
    if fmt and isinstance(fmt.get("http_headers"), dict):
        hdrs.update(fmt["http_headers"])
    for f in (info.get("requested_formats") or []):
        if isinstance(f.get("http_headers"), dict):
            hdrs.update(f["http_headers"])
    _remember_headers(stream, hdrs)
    title = (info.get("title") or "链接音频").strip()
    ext = info.get("ext") or "m4a"
    ctype = "audio/mp4" if ext in ("m4a", "mp4", "aac") else "audio/mpeg"
    return _ok(stream, title + "." + ext, ctype)


def _bili_resolve(url):
    """B站直连 API 解析：绕开 www.bilibili.com 对机房 IP 的 412 拦截。"""
    try:
        m = re.search(r"(BV[0-9A-Za-z]{10})", url)
        if not m and ("b23.tv" in url or "bili2233" in url):
            try:
                r = OPENER.open(_req(url), timeout=15)
                url = r.geturl()
                r.close()
            except Exception:
                return {"ok": False, "error": "B站短链展开失败，请改用完整视频链接（bilibili.com/video/BV…）"}
            m = re.search(r"(BV[0-9A-Za-z]{10})", url)
        if not m:
            return None
        bvid = m.group(1)
        hdrs = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
        ck = _bili_cookie_header()
        if ck:
            hdrs["Cookie"] = ck
        r = OPENER.open(_req("https://api.bilibili.com/x/web-interface/view?bvid=" + bvid, hdrs), timeout=20)
        info = json.loads(r.read().decode("utf-8", "ignore"))
        if info.get("code") != 0:
            return {"ok": False, "error": "B站解析失败：" + str(info.get("message") or info.get("code"))}
        d = info.get("data") or {}
        title = (d.get("title") or "B站音频").strip()
        cid = d.get("cid")
        pages = d.get("pages") or []
        if pages and pages[0].get("cid"):
            cid = pages[0]["cid"]
        pj_url = "https://api.bilibili.com/x/player/playurl?bvid=%s&cid=%s&fnval=16&fourk=1" % (bvid, cid)
        r = OPENER.open(_req(pj_url, hdrs), timeout=20)
        pj = json.loads(r.read().decode("utf-8", "ignore"))
        if pj.get("code") != 0:
            return {"ok": False, "error": "B站音频流获取失败：" + str(pj.get("message") or pj.get("code"))}
        pd = pj.get("data") or {}
        dash = pd.get("dash") or {}
        audios = dash.get("audio") or []
        stream = None
        if audios:
            audios.sort(key=lambda a: a.get("bandwidth") or 0, reverse=True)
            stream = audios[0].get("baseUrl") or audios[0].get("base_url")
        if not stream:
            durl = pd.get("durl") or []
            if durl:
                stream = durl[0].get("url")
        if not stream:
            return {"ok": False, "error": "B站未返回可用的音频流"}
        _remember_headers(stream, {"Referer": "https://www.bilibili.com/",
                                   "User-Agent": UA, "Origin": "https://www.bilibili.com"})
        return _ok(stream, title + ".m4a", "audio/mp4")
    except Exception as e:
        return {"ok": False, "error": "B站解析失败：" + str(e)[:100]}


# ---------- 网页抓取（文章剪藏）：只回传 HTML，正文提取在浏览器本地用 webxtract 完成 ----------
PAGE_MAX = 8 * 1024 * 1024


def _decode_html(raw, ctype_header):
    enc = ""
    m = re.search(r"charset=([\w\-]+)", ctype_header or "", re.I)
    if m:
        enc = m.group(1)
    if not enc:
        m = re.search(rb"<meta[^>]+charset=[\"\']?\s*([\w\-]+)", raw[:8192], re.I)
        if m:
            enc = m.group(1).decode("ascii", "ignore")
    enc = (enc or "utf-8").strip().lower()
    if enc in ("gb2312", "gbk", "gb18030", "x-gbk"):
        enc = "gb18030"
    elif enc in ("utf8", "utf-8"):
        enc = "utf-8"
    try:
        return raw.decode(enc, "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


def fetch_page(url):
    p0 = urllib.parse.urlparse(url)
    if p0.scheme not in ("http", "https") or not p0.hostname:
        return {"ok": False, "error": "只支持公网 http/https 链接"}
    if not safe_url(url):
        return {"ok": False, "error": "无法解析该域名（可能被网络限制），或地址指向内网不允许访问"}
    try:
        r = OPENER.open(_req(url, {"Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.6"}), timeout=25)
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": "链接返回 HTTP %d" % e.code}
    except Exception as e:
        return {"ok": False, "error": "无法访问该链接（%s）" % str(e)[:100]}
    try:
        final = r.geturl()
        if not safe_url(final):
            return {"ok": False, "error": "链接跳转到了不允许访问的地址"}
        ctype_full = r.headers.get("Content-Type") or ""
        ctype = ctype_full.split(";")[0].strip().lower()
        raw = r.read(PAGE_MAX + 1)
        truncated = len(raw) > PAGE_MAX
        if truncated:
            raw = raw[:PAGE_MAX]
        if ctype and not ("html" in ctype or "xml" in ctype or ctype.startswith("text/")):
            return {"ok": False, "error": "该链接不是网页（%s）" % ctype}
        text = _decode_html(raw, ctype_full)
        low = text[:4000].lower()
        if "<html" not in low and "<body" not in low and "<!doctype" not in low:
            return {"ok": False, "error": "返回内容不是 HTML 页面"}
        return {"ok": True, "html": text, "url": final, "bytes": len(raw), "truncated": truncated}
    finally:
        try:
            r.close()
        except Exception:
            pass


# ---------- X（Twitter）内容剪藏：X 页面未登录不可抓，走 api.fxtwitter.com（无需鉴权） ----------
X_STATUS_RE = re.compile(r"(?:x|twitter|fxtwitter|vxtwitter|fixupx)\.(?:com|net)/[^/]+/status(?:es)?/(\d+)", re.I)


def _fx_tweet(tid):
    r = OPENER.open(_req("https://api.fxtwitter.com/status/" + tid, {"Accept": "application/json"}), timeout=15)
    try:
        return json.loads(r.read().decode("utf-8", "ignore"))
    finally:
        try:
            r.close()
        except Exception:
            pass


def _draftjs_inline(text, block, entity_map):
    ranges = []
    for er in block.get("entityRanges") or []:
        ent = entity_map.get(str(er.get("key")))
        if not ent:
            continue
        if (ent.get("type") or "").upper() in ("LINK", "URL"):
            data = ent.get("data") or {}
            u = data.get("url") or data.get("href") or ""
            off = int(er.get("offset") or 0)
            ln = int(er.get("length") or 0)
            if u:
                ranges.append((off, off + ln, "[", "](" + u + ")"))
    for sr in block.get("inlineStyleRanges") or []:
        st = (sr.get("style") or "").upper()
        off = int(sr.get("offset") or 0)
        ln = int(sr.get("length") or 0)
        if st == "BOLD":
            ranges.append((off, off + ln, "**", "**"))
        elif st == "ITALIC":
            ranges.append((off, off + ln, "*", "*"))
        elif st == "CODE":
            ranges.append((off, off + ln, "`", "`"))
    # 从右往左插入，避免偏移错位
    for start, end, op, cl in sorted(ranges, key=lambda r: (-r[0], -r[1])):
        if 0 <= start <= end <= len(text):
            text = text[:start] + op + text[start:end] + cl + text[end:]
    return text


def _draftjs_to_md(content, entity_map, quoted=None):
    blocks = (content or {}).get("blocks") or []
    out = []
    for b in blocks:
        btype = (b.get("type") or "unstyled").lower()
        if btype == "atomic":
            # 嵌入的推文（TWEET 实体）用引用块呈现
            for er in b.get("entityRanges") or []:
                ent = entity_map.get(str(er.get("key")))
                if ent and (ent.get("type") or "").upper() == "TWEET":
                    q = (quoted or {}).get(str((ent.get("data") or {}).get("tweetId") or ""))
                    if q:
                        out.append(q)
            continue
        text = _draftjs_inline(b.get("text") or "", b, entity_map)
        if not text.strip():
            continue
        if btype == "header-one":
            out.append("# " + text)
        elif btype == "header-two":
            out.append("## " + text)
        elif btype == "header-three":
            out.append("### " + text)
        elif btype == "unordered-list-item":
            out.append("- " + text)
        elif btype == "ordered-list-item":
            out.append("1. " + text)
        elif btype == "blockquote":
            out.append("> " + text)
        elif btype == "code-block":
            out.append("```\n" + text + "\n```")
        else:
            out.append(text)
    return "\n\n".join(out)


def fetch_x(url):
    m = X_STATUS_RE.search(url or "")
    if not m:
        return {"ok": False, "error": "不是有效的 X 推文链接"}
    tid = m.group(1)
    try:
        j = _fx_tweet(tid)
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": "X 内容获取失败（HTTP %d）" % e.code}
    except Exception as e:
        return {"ok": False, "error": "X 内容获取失败（%s）" % str(e)[:80]}
    t = (j or {}).get("tweet") or {}
    if not t:
        return {"ok": False, "error": "X 内容获取失败：" + str((j or {}).get("message") or "推文不存在或已删除")}
    author = t.get("author") or {}
    name = (author.get("name") or "").strip()
    handle = (author.get("screen_name") or "").strip()
    authors = [name] if name else (["@" + handle] if handle else [])
    pub = ""
    try:
        from email.utils import parsedate_to_datetime
        pub = parsedate_to_datetime(t.get("created_at") or "").strftime("%Y-%m-%d")
    except Exception:
        pub = ""
    canon = "https://x.com/%s/status/%s" % (handle or "i", tid)
    art = t.get("article") or {}
    if art:
        content = art.get("content") or {}
        raw_map = content.get("entityMap") or []
        emap = {}
        if isinstance(raw_map, dict):
            emap = {str(k): v for k, v in raw_map.items()}
        elif isinstance(raw_map, list):
            for it in raw_map:
                if isinstance(it, dict) and it.get("key") is not None:
                    emap[str(it["key"])] = it.get("value") or {}
        qids = []
        for v in emap.values():
            if (v.get("type") or "").upper() == "TWEET":
                qid = str((v.get("data") or {}).get("tweetId") or "")
                if qid:
                    qids.append(qid)
        qids = list(dict.fromkeys(qids))[:8]
        quoted = {}
        if qids:
            try:
                from concurrent.futures import ThreadPoolExecutor

                def one(qid):
                    try:
                        qj = _fx_tweet(qid)
                        qt = (qj or {}).get("tweet") or {}
                        qa = qt.get("author") or {}
                        qtxt = (qt.get("text") or "").strip()
                        if not qtxt:
                            return qid, None
                        who = "@" + (qa.get("screen_name") or "") if qa.get("screen_name") else (qa.get("name") or "X")
                        return qid, "> **" + who + "**：" + qtxt.replace("\n", "\n> ")
                    except Exception:
                        return qid, None

                with ThreadPoolExecutor(max_workers=4) as ex:
                    for qid, q in ex.map(one, qids):
                        if q:
                            quoted[qid] = q
            except Exception:
                pass
        md = _draftjs_to_md(content, emap, quoted)
        if not md.strip():
            md = (t.get("text") or "").strip()
        if not md.strip():
            return {"ok": False, "error": "这条 X 内容没有可提取的正文"}
        title = (art.get("title") or "").strip() or md.split("\n")[0].strip()[:40]
        return {"ok": True, "article": {"isArticle": True, "title": title, "authors": authors, "publishedAt": pub,
                                        "site": "X", "markdown": md, "url": canon, "kind": "x"}}
    txt = (t.get("text") or "").strip()
    if not txt:
        return {"ok": False, "error": "这条 X 内容没有可提取的正文"}
    q = t.get("quote") or {}
    if q:
        qa = q.get("author") or {}
        qtxt = (q.get("text") or "").strip()
        if qtxt:
            txt += "\n\n> 引用 @" + (qa.get("screen_name") or "") + "：" + qtxt.replace("\n", "\n> ")
    title = txt.split("\n")[0].strip()
    if len(title) > 40:
        title = title[:40] + "…"
    return {"ok": True, "article": {"isArticle": True, "title": title, "authors": authors, "publishedAt": pub,
                                    "site": "X", "markdown": txt, "url": canon, "kind": "x"}}


def resolve(url):
    p0 = urllib.parse.urlparse(url)
    if p0.scheme not in ("http", "https") or not p0.hostname:
        return {"ok": False, "error": "只支持公网 http/https 链接"}
    if not safe_url(url):
        return {"ok": False, "error": "无法解析该域名（可能被网络限制），或地址指向内网不允许访问"}
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if _is_platform(host):
        if any(h in host for h in ("bilibili.com", "b23.tv", "bili2233.cn")):
            rb = _bili_resolve(url)
            if rb is not None and rb.get("ok"):
                return rb
            r = _ytdlp_resolve(url)
            if r is not None:
                return r
            return rb if rb is not None else r
        r = _ytdlp_resolve(url)
        if r is not None:
            return r
    try:
        r = OPENER.open(_req(url), timeout=25)
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": "链接返回 HTTP %d" % e.code}
    except Exception as e:
        r2 = _ytdlp_resolve(url)
        if r2 is not None:
            return r2
        return {"ok": False, "error": "无法访问该链接（%s）" % str(e)[:100]}
    try:
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        final = r.geturl()
        path = urllib.parse.urlparse(final).path
        ext = os.path.splitext(path)[1].lower()
        name = urllib.parse.unquote(os.path.basename(path)) or "链接音频"
        if (ctype.startswith("audio/") or ctype.startswith("video/")
                or (ctype in ("application/octet-stream", "") and ext in AUDIO_EXT)):
            return _ok(final, name, ctype or "audio/mpeg")
        if "html" in ctype or "xml" in ctype or "text/" in ctype or ctype == "":
            body = r.read(MAX_HTML)
            text = body.decode("utf-8", "ignore")
            audio, title = extract_audio(text, final)
            if not audio:
                r2 = _ytdlp_resolve(url)
                if r2 is not None:
                    return r2
                return {"ok": False,
                        "error": "未在该页面找到音频，可直接粘贴音频文件直链（.mp3 / .m4a 等）"}
            return _ok(audio, (title or name).strip(), "audio/mpeg")
        return {"ok": False, "error": "不支持的链接类型（%s）" % (ctype or "未知")}
    finally:
        try:
            r.close()
        except Exception:
            pass


# ---------- 同步：Notion / ima ----------
NOTION_VERSION = "2022-06-28"


def _api_json(url, method="POST", headers=None, payload=None, timeout=30):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        r = OPENER.open(req, timeout=timeout)
        body = r.read().decode("utf-8", "ignore")
        return r.status, (json.loads(body) if body.strip() else {})
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        try:
            j = json.loads(body)
        except Exception:
            j = {"message": body[:200]}
        return e.code, j


def _notion_headers(token):
    return {"Authorization": "Bearer " + token, "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json"}


def _notion_blocks(text):
    blocks = []
    for para in re.split(r"\n{2,}", (text or "").strip()):
        para = para.strip("\n")
        if not para.strip():
            continue
        for i in range(0, len(para), 1800):
            chunk = para[i:i + 1800]
            blocks.append({
                "object": "block", "type": "paragraph",
                "paragraph": {"rich_text": [{"type": "text", "text": {"content": chunk}}]},
            })
    return blocks


def notion_save(token, target, target_id, title, text):
    token = (token or "").strip()
    target_id = (target_id or "").strip()
    title = (title or "语音转写稿").strip()[:2000] or "语音转写稿"
    if not token:
        return {"ok": False, "error": "缺少 Notion Integration Token"}
    if not target_id:
        return {"ok": False, "error": "缺少目标页面或数据库 ID"}
    h = _notion_headers(token)
    all_blocks = _notion_blocks(text)
    blocks = all_blocks[:100]
    if target == "database":
        st, db = _api_json("https://api.notion.com/v1/databases/" + target_id, "GET", h)
        if st != 200:
            return {"ok": False, "error": "读取数据库失败：" + str(db.get("message") or st)[:160]}
        props = db.get("properties") or {}
        title_prop = next((k for k, v in props.items() if v.get("type") == "title"), None)
        if not title_prop:
            return {"ok": False, "error": "该数据库没有标题属性"}
        payload = {"parent": {"database_id": target_id},
                   "properties": {title_prop: {"title": [{"type": "text", "text": {"content": title}}]}},
                   "children": blocks}
    else:
        payload = {"parent": {"page_id": target_id},
                   "properties": {"title": {"title": [{"type": "text", "text": {"content": title}}]}},
                   "children": blocks}
    st, page = _api_json("https://api.notion.com/v1/pages", "POST", h, payload)
    if st != 200:
        return {"ok": False, "error": "写入 Notion 失败：" + str(page.get("message") or page)[:160]}
    pid = page.get("id")
    rest = all_blocks[100:]
    for i in range(0, len(rest), 100):
        _api_json("https://api.notion.com/v1/blocks/%s/children" % pid, "PATCH", h,
                  {"children": rest[i:i + 100]})
    return {"ok": True, "url": page.get("url") or "", "id": pid}


def ima_save(client_id, api_key, title, content, folder_id=""):
    client_id = (client_id or "").strip()
    api_key = (api_key or "").strip()
    if not client_id or not api_key:
        return {"ok": False, "error": "缺少 ima OpenAPI 凭证（Client ID / API Key）"}
    if not (content or "").strip():
        return {"ok": False, "error": "内容为空"}
    try:
        title = (title or "").encode("utf-8").decode("utf-8")
        content = content.encode("utf-8").decode("utf-8")
    except Exception:
        return {"ok": False, "error": "内容不是合法 UTF-8"}
    payload = {"content_format": 1, "content": content}
    if title.strip():
        payload["title"] = title.strip()[:200]
    if (folder_id or "").strip():
        payload["folder_id"] = folder_id.strip()
    req = urllib.request.Request(
        "https://ima.qq.com/openapi/note/v1/import_doc",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"ima-openapi-clientid": client_id, "ima-openapi-apikey": api_key,
                 "Content-Type": "application/json; charset=utf-8"})
    try:
        r = OPENER.open(req, timeout=45)
        j = json.loads(r.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        try:
            jj = json.loads(body)
            msg = "ima 返回错误 %s：%s" % (jj.get("code", e.code), jj.get("msg") or jj.get("message") or "")
        except Exception:
            msg = "ima 接口返回 HTTP %d：%s" % (e.code, body[:140])
        return {"ok": False, "error": msg}
    except Exception as e:
        return {"ok": False, "error": "ima 请求失败：" + str(e)[:120]}
    code = j.get("code", j.get("ret_code", 0))
    if code not in (0, "0", None):
        return {"ok": False, "error": "ima 返回错误 %s：%s" % (code, j.get("msg") or j.get("message") or "")}
    data = j.get("data") or {}
    return {"ok": True, "note_id": data.get("note_id") or data.get("doc_id") or ""}


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = urllib.parse.urlparse(self.path)
        if p.path == "/api/resolve":
            q = urllib.parse.parse_qs(p.query)
            url = (q.get("url") or [""])[0].strip()
            if not url:
                return self._json({"ok": False, "error": "缺少 url 参数"}, 400)
            return self._json(resolve(url))
        if p.path == "/api/audio":
            q = urllib.parse.parse_qs(p.query)
            return self._proxy_audio((q.get("url") or [""])[0].strip())
        if p.path == "/api/page":
            q = urllib.parse.parse_qs(p.query)
            url = (q.get("url") or [""])[0].strip()
            if not url:
                return self._json({"ok": False, "error": "缺少 url 参数"}, 400)
            return self._json(fetch_page(url))
        if p.path == "/api/x":
            q = urllib.parse.parse_qs(p.query)
            url = (q.get("url") or [""])[0].strip()
            if not url:
                return self._json({"ok": False, "error": "缺少 url 参数"}, 400)
            return self._json(fetch_x(url))
        if p.path.startswith("/cdn/"):
            return self._serve_cdn(p.path[5:])
        return super().do_GET()

    def _serve_cdn(self, rel):
        if not CDN_ALLOW_RE.match(rel):
            return self.send_error(404, "asset not found")
        local_fp = os.path.join(LOCAL_ASSETS, rel.replace("/", os.sep))
        ctype = "application/wasm" if rel.endswith(".wasm") else ("application/javascript" if rel.endswith((".js", ".mjs")) else "text/plain" if rel.endswith((".aff",".dic")) else "application/octet-stream")
        if os.path.exists(local_fp) and os.path.getsize(local_fp) > 0:
            return self._send_cached(local_fp, ctype)
        fp = os.path.join(CDN_CACHE, rel.replace("/", os.sep))
        if os.path.exists(fp) and os.path.getsize(fp) > 0:
            return self._send_cached(fp, ctype)
        lk = cdn_lock_for(rel)
        if not lk.acquire(timeout=20):
            return self.send_error(503, "asset is downloading, retry shortly")
        try:
            if os.path.exists(fp) and os.path.getsize(fp) > 0:
                return self._send_cached(fp, ctype)
            self._stream_and_cache(rel, fp, ctype)
        finally:
            lk.release()

    def _send_cached(self, fp, ctype):
        size = os.path.getsize(fp)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        try:
            with open(fp, "rb") as f:
                shutil.copyfileobj(f, self.wfile, 65536)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _stream_and_cache(self, rel, fp, ctype):
        """边下边回传边缓存：客户端立刻看到字节；即便客户端断开也继续把缓存下完。"""
        try:
            src = cdn_open_upstream(rel)
        except Exception:
            return self.send_error(502, "upstream unavailable")
        try:
            total = int(src.headers.get("Content-Length") or 0)
        except Exception:
            total = 0
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if total:
            self.send_header("Content-Length", str(total))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        tmp = "%s.%d.%d.part" % (fp, os.getpid(), threading.get_ident())
        client_ok = True
        got = 0
        ok = False
        try:
            with open(tmp, "wb") as f:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if client_ok:
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            client_ok = False
            if not total or got != total:
                raise IOError("truncated %d/%d" % (got, total))
            os.replace(tmp, fp)
            ok = True
        except Exception:
            pass
        finally:
            try:
                src.close()
            except Exception:
                pass
            if not ok:
                try:
                    os.remove(tmp)
                except Exception:
                    pass

    def do_POST(self):
        p = urllib.parse.urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        if n > 4_000_000:
            return self._json({"ok": False, "error": "内容过大"}, 413)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            return self._json({"ok": False, "error": "请求体不是合法 JSON"}, 400)
        if p.path == "/api/notion":
            return self._json(notion_save(body.get("token", ""), body.get("target", "page"),
                                          body.get("targetId", ""), body.get("title", ""),
                                          body.get("text", "")))
        if p.path == "/api/ima":
            return self._json(ima_save(body.get("clientId", ""), body.get("apiKey", ""),
                                       body.get("title", ""), body.get("content", ""),
                                       body.get("folderId", "")))
        if p.path == "/api/booklet":
            try:
                if ROOT not in sys.path:
                    sys.path.insert(0, ROOT)
                import booklet_pdf
                pdf = booklet_pdf.build_pdf_bytes({
                    "title": body.get("title", ""), "author": body.get("author", ""),
                    "source": body.get("source", ""), "date": body.get("date", ""),
                    "motto": body.get("motto", ""), "text": body.get("text", ""),
                })
            except Exception as e:
                return self._json({"ok": False, "error": "PDF 生成失败：" + str(e)[:180]}, 500)
            clean = re.sub(r"[\\/:*?\"<>|\s]+", "_", (body.get("title") or "转写稿")).strip("_")[:24] or "转写稿"
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition",
                             "attachment; filename=\"booklet.pdf\"; filename*=UTF-8''" +
                             urllib.parse.quote("见室读本-%s.pdf" % clean))
            self.send_header("Content-Length", str(len(pdf)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(pdf)
            return
        return self._json({"ok": False, "error": "not found"}, 404)

    def _proxy_audio(self, url):
        if not safe_url(url):
            self.send_error(400, "bad url")
            return
        headers = {"User-Agent": UA, "Accept": "*/*"}
        saved = STREAM_HEADERS.get(hashlib.sha1(url.encode("utf-8")).hexdigest())
        if saved:
            headers.update(saved)
        rng = self.headers.get("Range")
        if rng:
            headers["Range"] = rng
        try:
            r = OPENER.open(_req(url, headers), timeout=60)
        except Exception:
            self.send_error(502, "fetch failed")
            return
        try:
            self.send_response(r.status if r.status in (200, 206) else 200)
            self.send_header("Content-Type", r.headers.get("Content-Type") or "application/octet-stream")
            for k in ("Content-Length", "Content-Range", "Accept-Ranges"):
                v = r.headers.get(k)
                if v:
                    self.send_header(k, v)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            try:
                r.close()
            except Exception:
                pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    srv = Server(("0.0.0.0", PORT), Handler)
    print("shiyin server listening on 0.0.0.0:%d" % PORT, flush=True)
    srv.serve_forever()
