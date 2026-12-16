#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""小红书分享链接下载器 —— 无水印视频 / 原图（纯标准库实现）。

用法:
  X.bat <分享文本 | xhslink 短链 | 笔记链接 | 24 位笔记 ID> [更多...] [选项]

选项:
  -o, --out DIR       指定输出目录（默认：当前 cmd 目录）
  -c, --cookie STR    手动传入 Cookie，如 "a1=...; web_session=..."
      --cookie-file F 从 Netscape 格式 cookies.txt 读取 Cookie
      --firefox       强制从 FireFox 读取小红书 Cookie（默认自动尝试）
      --no-firefox    不读取火狐 Cookie
      --firefox-profile DIR  指定火狐配置目录（含 cookies.sqlite）
      --jpg           转为同名 JPG（magick/ffmpeg，原图保留）
      --cover         视频笔记额外保存封面图
      --live          图文笔记里的实况照片额外保存视频
  -f, --force         覆盖已存在的同名文件
      --flat          多图不建目录，直接平铺到输出目录
      --dry-run       只解析、不下载
  -q, --quiet         精简输出
  -h, --help          显示帮助

说明:
  * 视频取网页端可获得的最高码流（登录态通常 1080p，未登录常见 720p），无水印。
  * 图片默认下载服务端原始文件（HEIC/JPG/PNG，无水印）；网页渲染图带水印，仅在原图失败时兜底。
  * 需要登录才能看的笔记：先在火狐登录小红书，再运行（自动读取 Cookie）；
    登录 Cookie 也会让视频拿到更高清晰度。也可用 --cookie 手动传入。
  * 链接里带 &、标题里带 | 时，整段口令必须用双引号包住；
    也可以先复制口令，然后不带参数运行 X.bat（读剪贴板）。
"""

from __future__ import annotations

import datetime
import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:135.0) "
      "Gecko/20100101 Firefox/135.0")

BASE_HEADERS = {
    "User-Agent": UA,
    "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
               "image/avif,image/webp,*/*;q=0.8"),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    "Accept-Encoding": "identity",
    "Referer": "https://www.xiaohongshu.com/",
    "Connection": "close",
}

ID_RE = re.compile(r"[0-9a-f]{24}")
SHORT_RE = re.compile(r"https?://xhslink\.com/[A-Za-z0-9/_.-]+")
NOTE_URL_RE = re.compile(
    r"https?://(?:www\.|m\.)?xiaohongshu\.com/(?:explore|discovery/item)/"
    r"([0-9a-f]{24})(?:\?([^\s\"'<>]*))?")


def out(msg: str = "") -> None:
    try:
        sys.stdout.write(msg + "\n")
        sys.stdout.flush()
    except OSError:
        pass


def warn(msg: str) -> None:
    out(msg)


def fmt_size(n: float) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.2f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{int(n)} B"


def read_clipboard() -> str:
    """读取 Windows 剪贴板文本（纯标准库）。"""
    if os.name != "nt":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        CF_UNICODETEXT = 13
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.GetClipboardData.restype = wintypes.HANDLE
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        if not user32.OpenClipboard(None):
            return ""
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()
    except Exception:
        return ""


# ---------------------------------------------------------------- 网页请求

class Session:
    def __init__(self, cookie: str = ""):
        self.cookie = cookie.strip()
        self.headers = dict(BASE_HEADERS)
        if self.cookie:
            self.headers["Cookie"] = self.cookie

    def open(self, url: str, headers: dict | None = None, timeout: int = 25,
             with_cookie: bool = True):
        h = dict(self.headers)
        if not with_cookie:
            h.pop("Cookie", None)
        if headers:
            h.update(headers)
        req = urllib.request.Request(url, headers=h)
        return urllib.request.urlopen(req, timeout=timeout)

    def get_text(self, url: str, timeout: int = 25) -> str:
        with self.open(url, timeout=timeout) as r:
            raw = r.read()
            charset = r.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, "replace")

    def get_text_curl(self, url: str, timeout: int = 30) -> str:
        """用系统 curl 兜底：Python TLS 指纹在无登录态时会被跳登录页。"""
        curl = shutil.which("curl")
        if not curl:
            return ""
        cmd = [curl, "-sS", "-L", "--max-time", str(timeout),
               "-A", UA,
               "-H", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
               "-H", "Accept-Language: zh-CN,zh;q=0.9,en;q=0.6",
               "-H", "Referer: https://www.xiaohongshu.com/"]
        if self.cookie:
            cmd += ["-H", f"Cookie: {self.cookie}"]
        cmd.append(url)
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=timeout + 5)
        except Exception:
            return ""
        if r.returncode != 0 or not r.stdout:
            return ""
        return r.stdout.decode("utf-8", "replace")


# ---------------------------------------------------------------- 参数解析

def parse_cli(argv: list[str]) -> dict:
    opts = {
        "input": "",
        "out": ".",
        "cookie": "",
        "cookie_file": "",
        "firefox": None,          # None=自动, True=强制, False=禁用
        "firefox_profile": "",
        "jpg": False,
        "cover": False,
        "live": False,
        "force": False,
        "flat": False,
        "dry_run": False,
        "quiet": False,
    }
    rest: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-h", "--help"):
            print(__doc__)
            raise SystemExit(0)
        if a in ("-o", "--out") and i + 1 < len(argv):
            opts["out"] = argv[i + 1]
            i += 2
        elif a.startswith("--out="):
            opts["out"] = a.split("=", 1)[1]
            i += 1
        elif a in ("-c", "--cookie") and i + 1 < len(argv):
            opts["cookie"] = argv[i + 1]
            i += 2
        elif a.startswith("--cookie="):
            opts["cookie"] = a.split("=", 1)[1]
            i += 1
        elif a == "--cookie-file" and i + 1 < len(argv):
            opts["cookie_file"] = argv[i + 1]
            i += 2
        elif a == "--firefox-profile" and i + 1 < len(argv):
            opts["firefox_profile"] = argv[i + 1]
            opts["firefox"] = True
            i += 2
        elif a == "--firefox":
            opts["firefox"] = True
            i += 1
        elif a == "--no-firefox":
            opts["firefox"] = False
            i += 1
        elif a == "--jpg":
            opts["jpg"] = True
            i += 1
        elif a == "--cover":
            opts["cover"] = True
            i += 1
        elif a == "--live":
            opts["live"] = True
            i += 1
        elif a in ("-f", "--force"):
            opts["force"] = True
            i += 1
        elif a == "--flat":
            opts["flat"] = True
            i += 1
        elif a == "--dry-run":
            opts["dry_run"] = True
            i += 1
        elif a in ("-q", "--quiet"):
            opts["quiet"] = True
            i += 1
        elif a.startswith("-") and len(a) > 1:
            out(f"忽略未知选项: {a}")
            i += 1
        else:
            rest.append(a)
            i += 1

    opts["input"] = " ".join(rest).strip()
    return opts


# ---------------------------------------------------------------- Cookie

def read_firefox_cookies(profile_dir: str = "") -> tuple[str, str]:
    """返回 (cookie_header, 配置名)。"""
    paths: list[str] = []
    if profile_dir:
        p = Path(profile_dir) / "cookies.sqlite"
        if p.exists():
            paths.append(str(p))
    else:
        appdata = os.environ.get("APPDATA", "")
        local = os.environ.get("LOCALAPPDATA", "")
        scoop = os.environ.get("SCOOP", r"E:\Scoop")
        for base in (appdata, local):
            if base:
                paths += glob.glob(os.path.join(base, "Mozilla", "Firefox",
                                                "Profiles", "*", "cookies.sqlite"))
        paths += glob.glob(os.path.join(scoop, "persist", "firefox", "**",
                                        "cookies.sqlite"), recursive=True)
    paths = [p for p in dict.fromkeys(paths) if os.path.exists(p)]
    paths.sort(key=lambda p: os.path.getmtime(p), reverse=True)

    for db in paths:
        rows = []
        try:
            con = sqlite3.connect(f"file:{db}?immutable=1", uri=True)
            try:
                rows = con.execute(
                    "select name, value, expiry from moz_cookies "
                    "where host like '%xiaohongshu.com' or host like '%xhslink.com'"
                ).fetchall()
            finally:
                con.close()
        except sqlite3.Error:
            tmp = os.path.join(tempfile.gettempdir(), "xhs_cookies_copy.sqlite")
            try:
                shutil.copy2(db, tmp)
                con = sqlite3.connect(tmp)
                rows = con.execute(
                    "select name, value, expiry from moz_cookies "
                    "where host like '%xiaohongshu.com' or host like '%xhslink.com'"
                ).fetchall()
                con.close()
            except Exception:
                continue
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

        now = time.time()
        jar: dict[str, str] = {}
        for name, value, expiry in rows:
            if expiry and expiry < now:
                continue
            jar[name] = value or ""
        if jar:
            header = "; ".join(f"{k}={v}" for k, v in jar.items())
            return header, Path(db).parent.name
    return "", ""


def read_cookie_file(path: str) -> str:
    jar: dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) >= 7:
                    jar[parts[5]] = parts[6]
                elif "=" in line:
                    k, v = line.split("=", 1)
                    jar[k.strip()] = v.strip()
    except OSError as e:
        warn(f"读取 Cookie 文件失败: {e}")
    return "; ".join(f"{k}={v}" for k, v in jar.items())


# ---------------------------------------------------------------- 链接解析

def parse_targets(text: str) -> list[dict]:
    targets: list[dict] = []
    seen: set[str] = set()

    def add(kind: str, value: str, token: str = ""):
        key = value
        if key in seen:
            for t in targets:
                if t["value"] == key and token and not t["token"]:
                    t["token"] = token
            return
        seen.add(key)
        targets.append({"kind": kind, "value": value, "token": token})

    for m in SHORT_RE.finditer(text):
        add("short", m.group(0).rstrip(".,，。"))

    for m in NOTE_URL_RE.finditer(text):
        note_id, query = m.group(1), m.group(2) or ""
        token = ""
        qs = urllib.parse.parse_qs(query)
        if qs.get("xsec_token"):
            token = qs["xsec_token"][0]
        add("id", note_id, token)

    stripped = NOTE_URL_RE.sub(" ", SHORT_RE.sub(" ", text))
    for m in ID_RE.finditer(stripped):
        add("id", m.group(0))

    # 分享口令代码（如 95ZHortWMnx、ZOiljlyhEyrzaua）：带数字或至少 3 个大写字母
    if not targets:
        for m in re.finditer(r"(?<![0-9A-Za-z])([A-Za-z0-9]{8,16})(?![0-9A-Za-z])",
                             stripped):
            code = m.group(1)
            if sum(c.isdigit() for c in code) >= 1 or \
                    sum(c.isupper() for c in code) >= 3:
                add("short", f"https://xhslink.com/o/{code}")
    return targets


def resolve_short(session: Session, url: str) -> tuple[str, str, str]:
    """短链 -> (笔记ID, xsec_token, 最终URL)"""
    final = url
    try:
        with session.open(url) as r:
            final = r.geturl()
            r.read(2048)
    except urllib.error.HTTPError as e:
        warn(f"短链请求失败 HTTP {e.code}: {url}")
    except Exception as e:
        warn(f"短链请求失败: {e}")

    # 被登录页拦截时，真实地址在 redirectPath 里
    if "/login" in final and "redirectPath=" in final:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(final).query)
        if qs.get("redirectPath"):
            final = urllib.parse.unquote(qs["redirectPath"][0])

    note_id = ""
    token = ""
    m = NOTE_URL_RE.search(final)
    if m:
        note_id = m.group(1)
        qs = urllib.parse.parse_qs(m.group(2) or "")
        if qs.get("xsec_token"):
            token = qs["xsec_token"][0]
    if not note_id:
        m2 = re.search(r"(?:explore|discovery/item)/([0-9a-f]{24})", final)
        if m2:
            note_id = m2.group(1)
    if not note_id:
        m3 = ID_RE.search(final)
        if m3:
            note_id = m3.group(0)
    return note_id, token, final


# ---------------------------------------------------------------- 页面解析

def _match_brace(text: str, start: int) -> int:
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
    return -1


def _sanitize_json(raw: str) -> str:
    """把 JSON 里的裸 undefined/NaN/Infinity 换成 null（字符串内不动）。"""
    out_chars: list[str] = []
    i = 0
    n = len(raw)
    in_str = False
    esc = False
    tokens = {"undefined": "null", "NaN": "null", "Infinity": "null"}
    while i < n:
        ch = raw[i]
        if in_str:
            out_chars.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out_chars.append(ch)
            i += 1
            continue
        matched = False
        for tok, repl in tokens.items():
            if raw.startswith(tok, i):
                before_ok = i == 0 or not (raw[i - 1].isalnum() or raw[i - 1] in "_$")
                j = i + len(tok)
                after_ok = j >= n or not (raw[j].isalnum() or raw[j] in "_$")
                if before_ok and after_ok:
                    out_chars.append(repl)
                    i = j
                    matched = True
                    break
        if matched:
            continue
        out_chars.append(ch)
        i += 1
    return "".join(out_chars)


def _placeholder_token(token: str) -> bool:
    t = (token or "").strip()
    return t in {"...", "…", "xxx", "XXX", "token", "TOKEN"} or len(t) < 10


def clipboard_token_for(session: Session, note_id: str) -> str:
    """从剪贴板里找同一笔记的有效 xsec_token（支持短链）。"""
    clip = read_clipboard().strip()
    if not clip:
        return ""
    for t in parse_targets(clip):
        if t["kind"] == "short":
            nid, tok, _ = resolve_short(session, t["value"])
            if nid == note_id and tok and not _placeholder_token(tok):
                return tok
        elif t["value"] == note_id and not _placeholder_token(t.get("token", "")):
            return t["token"]
    return ""


def parse_state(html: str) -> dict | None:
    m = re.search(r"window\.__INITIAL_STATE__\s*=\s*", html)
    if not m:
        return None
    start = m.end()
    end = _match_brace(html, start)
    if end < 0:
        return None
    raw = html[start:end]
    try:
        return json.loads(_sanitize_json(raw))
    except json.JSONDecodeError:
        return None


def parse_meta(html: str) -> dict:
    meta: dict[str, str] = {}
    for tag in re.findall(r"<meta\b[^>]*>", html, re.I):
        attrs = dict((k.lower(), v) for k, v in
                     re.findall(r'([\w:-]+)\s*=\s*"([^"]*)"', tag))
        key = attrs.get("property") or attrs.get("name")
        if key and "content" in attrs:
            meta.setdefault(key.lower(), attrs["content"])
    return meta


def find_note(state: dict, note_id: str) -> dict | None:
    note_state = state.get("note") or {}
    detail = note_state.get("noteDetailMap") or {}
    ordered = []
    if note_id in detail:
        ordered.append(detail[note_id])
    ordered += [v for k, v in detail.items() if k != note_id]
    for item in ordered:
        if not isinstance(item, dict):
            continue
        n = item.get("note") if isinstance(item.get("note"), dict) else item
        if n and (n.get("noteId") or n.get("imageList") or n.get("video")):
            return n
    return None


def fetch_note(session: Session, note_id: str, token: str,
               force_curl: bool = False) -> tuple[dict | None, str]:
    """返回 (note, 最后一次错误信息)。"""
    token_q = urllib.parse.quote(token, safe="") if token else ""
    urls = [
        f"https://www.xiaohongshu.com/explore/{note_id}"
        + (f"?xsec_token={token_q}&xsec_source=pc_share" if token_q else ""),
        f"https://www.xiaohongshu.com/discovery/item/{note_id}"
        + (f"?xsec_token={token_q}&xsec_source=pc_share" if token_q else ""),
    ]

    def from_html(html: str) -> dict | None:
        state = parse_state(html)
        if state:
            n = find_note(state, note_id)
            if n:
                return n
        meta = parse_meta(html)
        vurl = meta.get("og:video")
        if vurl:
            if vurl.startswith("//"):
                vurl = "https:" + vurl
            return {
                "noteId": note_id,
                "type": "video",
                "title": (meta.get("og:title") or "").split(" - 小红书")[0],
                "video": {"media": {"stream": {"h264": [{
                    "masterUrl": vurl,
                    "width": 0, "height": 0, "videoBitrate": 0,
                    "format": "mp4", "qualityType": "web",
                }]}}},
                "imageList": [],
                "_from_meta": True,
            }
        return None

    use_curl = bool(shutil.which("curl"))
    last_err = ""
    for url in urls:
        html = ""
        if not force_curl:
            try:
                html = session.get_text(url)
            except urllib.error.HTTPError as e:
                last_err = f"HTTP {e.code}"
            except Exception as e:
                last_err = str(e)

        if html:
            note = from_html(html)
            if note:
                return note, ""
            if "/login" in html[:3000] or "redirectPath" in html[:5000]:
                last_err = "需要登录"
            else:
                last_err = "页面中没有笔记数据（xsec_token 可能缺失/过期）"

        if use_curl and (force_curl or not html):
            html = session.get_text_curl(url)
            if html:
                note = from_html(html)
                if note:
                    return note, ""
                if "/login" not in html[:3000]:
                    last_err = "页面中没有笔记数据（xsec_token 可能缺失/过期）"
    return None, last_err


# ---------------------------------------------------------------- 媒体选择

VIDEO_CDNS = ("sns-video-bd.xhscdn.com", "sns-video-qc.xhscdn.com",
              "sns-video-hw.xhscdn.com", "sns-video-qn.xhscdn.com")


def _as_dict(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            obj = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return obj if isinstance(obj, dict) else {}
    return {}


def origin_video_urls(note: dict) -> list[str]:
    """上传原始文件（video.consumer.originVideoKey），存在时优先。"""
    video = _as_dict(note.get("video"))
    keys: list[str] = []

    def walk(obj, depth: int = 0):
        if depth > 6:
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k.lower() in ("originvideokey", "origin_video_key"):
                    if isinstance(v, str) and v.strip():
                        keys.append(v.strip())
                else:
                    walk(v, depth + 1)
        elif isinstance(obj, list):
            for item in obj[:20]:
                walk(item, depth + 1)

    walk(video)
    hosts = VIDEO_CDNS
    return [f"https://{h}/{k}" for k in dict.fromkeys(keys) for h in hosts]


def video_streams(note: dict) -> list[dict]:
    streams: list[dict] = []
    media = _as_dict(_as_dict(note.get("video")).get("media"))
    raw = _as_dict(media.get("stream"))

    def collect(src: dict):
        for codec, lst in (src or {}).items():
            if not isinstance(lst, list):
                continue
            for s in lst:
                if not isinstance(s, dict):
                    continue
                url = s.get("masterUrl") or s.get("master_url") or ""
                backups = s.get("backupUrls") or s.get("backup_urls") or []
                urls = [u for u in [url] + list(backups) if u]
                if not urls:
                    continue
                streams.append({
                    "codec": codec,
                    "width": int(s.get("width") or 0),
                    "height": int(s.get("height") or 0),
                    "bitrate": int(s.get("videoBitrate") or s.get("avg_bitrate") or 0),
                    "format": s.get("format") or "mp4",
                    "urls": urls,
                    "stream_type": (s.get("streamType") or s.get("stream_type")
                                    or 0),
                })

    collect(raw)
    if not streams:
        mv = _as_dict(_as_dict(note.get("video")).get("mediaV2"))
        if mv:
            collect(_as_dict(mv.get("stream")))

    def rank(s: dict):
        codec_rank = {"h264": 0, "h265": 1, "av1": 2, "h266": 3}.get(s["codec"], 9)
        return (s["width"] * s["height"], s["bitrate"], -codec_rank)

    streams.sort(key=rank, reverse=True)
    # 259/309 是带“小红书”台标的预览流；有干净流时优先干净流
    clean = [s for s in streams if s["stream_type"] not in (259, 309)]
    if clean:
        streams = clean
    origins = origin_video_urls(note)
    if origins:
        fallback = streams[0]["urls"] if streams else []
        streams.insert(0, {
            "codec": "origin",
            "width": 0,
            "height": 0,
            "bitrate": streams[0]["bitrate"] if streams else 0,
            "format": "mp4",
            "urls": list(dict.fromkeys(origins + list(fallback))),
            "stream_type": 0,
            "origin": True,
        })
    return streams


def image_sources(img: dict) -> list[str]:
    """原图优先，其次网页渲染图。"""
    fid = (img.get("fileId") or img.get("traceId") or "").strip()
    urls: list[str] = []
    if fid:
        for host in ("sns-img-bd.xhscdn.com", "sns-img-qc.xhscdn.com",
                     "sns-img-hw.xhscdn.com", "ci.xiaohongshu.com"):
            urls.append(f"https://{host}/{fid}")
    for key in ("urlDefault", "urlPre"):
        u = img.get(key)
        if u:
            urls.append(u)
    for info in img.get("infoList") or []:
        u = info.get("url")
        if u:
            urls.append(u)
    return list(dict.fromkeys(urls))


def jpg_sources(img: dict) -> list[str]:
    fid = (img.get("fileId") or img.get("traceId") or "").strip()
    w = int(img.get("width") or 0) or 2048
    urls: list[str] = []
    if fid:
        urls.append(f"https://sns-img-bd.xhscdn.com/{fid}?imageView2/2/w/{w}/format/jpg")
        urls.append(f"https://ci.xiaohongshu.com/{fid}?imageView2/2/w/{w}/format/jpg")
    urls += [u for u in (img.get("urlDefault"), img.get("urlPre")) if u]
    return list(dict.fromkeys(urls))


# ---------------------------------------------------------------- 下载

def _probe_ext(data: bytes, content_type: str) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftypheim"):
        return ".heic"
    if data[4:12] == b"ftypavif":
        return ".avif"
    ct = (content_type or "").lower()
    for key, ext in (("jpeg", ".jpg"), ("png", ".png"), ("webp", ".webp"),
                     ("heic", ".heic"), ("avif", ".avif"), ("mp4", ".mp4")):
        if key in ct:
            return ext
    return ""


def _download_media(session: Session, urls: list[str], dest: Path,
                    referer: str = "https://www.xiaohongshu.com/",
                    quiet: bool = False, is_video: bool = False) -> bool:
    """依次尝试候选地址，成功写入 dest；下载统一走项目的 fetch 引擎。"""
    from fetch.download import fetch
    from transport import curl_session
    urls = [u for u in urls if u]
    if not urls:
        return False
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    curl_session.set_site_headers("xiaohongshu.com", {"Referer": referer})
    if session.cookie:
        curl_session.set_site_cookies("xiaohongshu.com", session.cookie)
    result = fetch(urls[0], str(dest.parent), filename=dest.name, candidates=urls)
    return bool(result.ok)

def _cleanup(p: Path) -> None:
    try:
        p.unlink()
    except OSError:
        pass


# ---------------------------------------------------------------- 文件名

_WIN_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | \
            {f"LPT{i}" for i in range(1, 10)}


def safe_stem(text: str, note_id: str) -> str:
    text = (text or "").strip()
    text = _WIN_BAD.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if not text:
        text = f"xhs_{note_id[:8]}"
    text = text[:80].strip(" .")
    if text.upper() in _RESERVED:
        text = "_" + text
    return text or f"xhs_{note_id[:8]}"


def sniff_ext(path: Path) -> str:
    try:
        with open(path, "rb") as f:
            return _probe_ext(f.read(32), "")
    except OSError:
        return ""


# ---------------------------------------------------------------- 转换

def find_converters() -> list[tuple[str, str]]:
    return [(name, p) for name in ("magick", "ffmpeg")
            if (p := shutil.which(name))]


def find_converter() -> tuple[str, str]:
    tools = find_converters()
    return tools[0] if tools else ("", "")


def convert_image(src: Path, tools: list[tuple[str, str]], fmt: str) -> Path | None:
    """按 magick → ffmpeg 顺序转 fmt，原图保留。"""
    dst = src.with_suffix(f".{fmt}")
    if dst == src:
        return src
    if dst.exists() and dst.stat().st_size > 0:
        return dst
    for tool, exe in tools:
        if tool == "magick":
            cmd = [exe, str(src), "-strip", str(dst)]
        else:
            cmd = [exe, "-y", "-loglevel", "error", "-i", str(src),
                   "-q:v", "2", str(dst)]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=180)
            if r.returncode == 0 and dst.exists() and dst.stat().st_size > 0:
                return dst
        except Exception:
            pass
        if dst.exists() and dst.stat().st_size == 0:
            _cleanup(dst)
    return None


def convert_heic_to_jpg(src: Path, tool: str, exe: str) -> Path | None:
    return convert_image(src, [(tool, exe)], "jpg")


# ---------------------------------------------------------------- 主流程

def human_note(note: dict) -> tuple[str, str]:
    title = (note.get("title") or "").strip()
    if not title:
        desc = (note.get("desc") or "").splitlines()
        title = desc[0].strip() if desc else ""
    author = ((note.get("user") or {}).get("nickname")
              or (note.get("user") or {}).get("nickName") or "").strip()
    return title, author


def unique_path(path: Path, tag: str = "xhs", is_dir: bool = False) -> Path:
    """已存在则返回 name-xhs1 / name-xhs2…；先剥掉旧的 -xhsN，避免叠加。"""
    if not path.exists():
        return path
    if is_dir or not path.suffix:
        stem, suffix = path.name, ""
    else:
        stem, suffix = path.stem, path.suffix
    stem = re.sub(rf"-{tag}\d+$", "", stem)
    index = 1
    while True:
        candidate = path.with_name(f"{stem}-{tag}{index}{suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def note_date(note: dict) -> str:
    try:
        t = int(note.get("time") or 0) / 1000
        return datetime.datetime.fromtimestamp(t).strftime("%Y.%m.%d") if t else ""
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


def note_stem(note: dict, title: str, author: str, note_id: str) -> str:
    """作者-标题-日期，和抖音解析器的目录/文件命名保持一致。"""
    date = note_date(note)
    core = safe_stem("-".join(p for p in (author, title) if p), note_id)
    if date:
        core = f"{core[:64]}-{date}"
    return safe_stem(core, note_id)


def process_target(session: Session, target: dict, opts: dict) -> bool:
    out_dir = Path(opts["out"]).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    note_id = target["value"]
    token = target.get("token", "")
    if target["kind"] == "short":
        note_id, token, final = resolve_short(session, target["value"])
        if not note_id:
            warn(f"短链解析失败，未找到笔记 ID: {target['value']}")
            return False

    note, err = fetch_note(session, note_id, token)
    if not note:
        # token 过期/占位符时，用剪贴板里的同笔记口令（含短链）再试一次
        alt = clipboard_token_for(session, note_id)
        if alt and alt != token:
            note, err = fetch_note(session, note_id, alt)
            if note:
                token = alt
                if not opts["quiet"]:
                    out("原 token 失效，已改用剪贴板里的新 token")
    if not note:
        warn(f"笔记 {note_id} 解析失败：{err}")
        if not token:
            warn("  提示：请复制完整分享口令（含 xhslink 短链或 xsec_token），"
                 "不要只给笔记 ID。")
        else:
            warn("  提示：该笔记可能需要登录。先在火狐登录小红书后重试，"
                 "或用 --cookie 传入登录 Cookie。")
        return False

    # 小红书随机返回 259/309 带台标预览流或 258 干净流；重抓到干净流为止
    if note.get("video"):
        def score(n: dict) -> tuple[int, int, int]:
            st = video_streams(n)
            if not st:
                return (0, 0, 0)
            clean = 1 if st[0]["stream_type"] not in (259, 309) else 0
            return (clean, st[0]["width"] * st[0]["height"], st[0]["bitrate"])
        best = score(note)
        for _ in range(10):
            if best[0] == 1:
                break
            n2, _ = fetch_note(session, note_id, token, force_curl=True)
            if not n2 or not n2.get("video"):
                break
            s2 = score(n2)
            if s2 > best:
                note, best = n2, s2

    title, author = human_note(note)
    stem = note_stem(note, title, author, note_id)
    streams = video_streams(note) if note.get("video") else []
    images = [im for im in (note.get("imageList") or [])
              if isinstance(im, dict) and (im.get("fileId") or im.get("urlDefault"))]
    # 去重
    seen_fid: set[str] = set()
    uniq: list[dict] = []
    for im in images:
        key = im.get("fileId") or im.get("urlDefault")
        if key in seen_fid:
            continue
        seen_fid.add(key)
        uniq.append(im)
    images = uniq

    if not opts["quiet"]:
        out(f"笔记：{title or '(无标题)'}")
        if author:
            out(f"作者：{author}")
        if streams:
            best = streams[0]
            if best.get("origin"):
                out("类型：视频 · 上传原文件 · 原始码率")
            else:
                res = (f"{best['width']}x{best['height']}"
                       if best["width"] else "未知分辨率")
                out(f"类型：视频 · {res} · {best['codec']} · "
                    f"{fmt_size(best['bitrate'] / 8)}/s")
        elif images:
            out(f"类型：图文 · {len(images)} 张")
        target_dir = (out_dir / stem
                      if images and not streams and len(images) > 1
                      and not opts["flat"] else out_dir)
        out(f"输出：{target_dir}")

    if opts["dry_run"]:
        return True

    ok = 0
    fail = 0
    t0 = time.monotonic()

    if streams:
        best = streams[0]
        dest = out_dir / f"{stem}.{best['format'] or 'mp4'}"
        if dest.exists():
            if opts["force"]:
                _cleanup(dest)
            else:
                dest = unique_path(dest)
        if not opts["quiet"]:
            out(f"下载视频：{dest.name}")
        if _download_media(session, best["urls"], dest, quiet=opts["quiet"],
                    is_video=True):
            ok += 1
            if not opts["quiet"]:
                out(f"完成视频 · {fmt_size(dest.stat().st_size)}")
        else:
            fail += 1

        if opts["cover"] and images:
            tmp = out_dir / f".{stem}_cover.download"
            if _download_media(session, jpg_sources(images[0]), tmp,
                        quiet=opts["quiet"]):
                ext = sniff_ext(tmp) or ".jpg"
                cov = out_dir / f"{stem}_cover{ext}"
                if cov.exists():
                    if opts["force"]:
                        _cleanup(cov)
                    else:
                        cov = unique_path(cov)
                tmp.replace(cov)
                ok += 1
                if not opts["quiet"]:
                    out(f"封面：{cov.name}")
            else:
                warn("封面下载失败")
    elif images:
        want = "jpg" if opts["jpg"] else ""
        tools = find_converters() if want else []
        if want and not tools:
            warn("未找到 magick/ffmpeg，改用网页 JPG（带平台水印）")
        count = len(images)
        img_dir = out_dir
        if count > 1 and not opts["flat"]:
            img_dir = unique_path(out_dir / stem, is_dir=True)
            img_dir.mkdir(parents=True, exist_ok=True)
        tasks = list(enumerate(images, 1))

        def work(item):
            i, im = item
            base = f"{i:02d}" if count > 1 else stem
            tmp = img_dir / f".{base}.download"
            urls = (jpg_sources(im) if (want == "jpg" and not tools)
                    else image_sources(im))
            if not _download_media(session, urls, tmp, quiet=True):
                return i, None, "下载失败"
            ext = sniff_ext(tmp)
            if not ext:
                _cleanup(tmp)
                return i, None, "未知格式"
            final = img_dir / f"{base}{ext}"
            if final.exists():
                if opts["force"]:
                    _cleanup(final)
                else:
                    final = unique_path(final)
            try:
                tmp.replace(final)
            except OSError as e:
                _cleanup(tmp)
                return i, None, f"保存失败({e})"
            if want and tools and final.suffix.lower() != f".{want}":
                conv = convert_image(final, tools, want)
                if conv:
                    final = conv
            return i, final, ""

        workers = min(4, max(1, len(tasks)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(work, t) for t in tasks]
            results = [f.result() for f in futures]

        for i, final, err in sorted(results, key=lambda x: x[0]):
            if final:
                ok += 1
                if not opts["quiet"]:
                    if err == "skip":
                        out(f"[{i:02d}/{count:02d}] 已存在  {final.name}")
                    else:
                        out(f"[{i:02d}/{count:02d}] {fmt_size(final.stat().st_size):>8}"
                            f"  {final.name}")
            else:
                fail += 1
                warn(f"[{i:02d}/{count:02d}] {err}")

        if opts["live"]:
            live_items = [(i, im) for i, im in enumerate(images, 1)
                          if isinstance(im.get("video"), dict)]
            for i, im in live_items:
                lstreams = video_streams(im)
                if not lstreams:
                    continue
                dest = img_dir / f"{i:02d}_live.mp4"
                if dest.exists():
                    if opts["force"]:
                        _cleanup(dest)
                    else:
                        dest = unique_path(dest)
                if _download_media(session, lstreams[0]["urls"], dest,
                            quiet=opts["quiet"], is_video=True):
                    ok += 1
    else:
        warn("没有可下载的视频或图片")
        return False

    cost = time.monotonic() - t0
    out(f"完成：成功 {ok} 个" + (f"，失败 {fail} 个" if fail else "")
        + f"，用时 {cost:.1f}s")
    return fail == 0 and ok > 0


# ---------------------------------------------------------------- 项目统一入口

def is_xiaohongshu(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return (host == "xhslink.com" or host.endswith(".xhslink.com")
            or host == "xiaohongshu.com" or host.endswith(".xiaohongshu.com"))


matches = is_xiaohongshu


def _register_site(session: Session) -> None:
    from transport import curl_session
    curl_session.set_site_headers("xiaohongshu.com",
                                  {"Referer": "https://www.xiaohongshu.com/"})
    if session.cookie:
        curl_session.set_site_cookies("xiaohongshu.com", session.cookie)


def _pick_stream(note: dict) -> tuple[int, int, int]:
    st = video_streams(note)
    if not st:
        return (0, 0, 0)
    clean = 1 if st[0]["stream_type"] not in (259, 309) else 0
    return (clean, st[0]["width"] * st[0]["height"], st[0]["bitrate"])


def _run_fetch(urls: list[str], out_dir: Path, name: str, stop=None,
               progress_factory=None):
    from fetch.download import fetch
    urls = [u for u in urls if u]
    if not urls:
        return None
    bar = progress_factory() if progress_factory else None
    try:
        return fetch(urls[0], str(out_dir), filename=name,
                     progress=bar, stop=stop, candidates=urls)
    finally:
        if bar is not None and hasattr(bar, "finish"):
            bar.finish()


def download(url: str, output_dir: str, filename: str | None = None,
             stop=None, progress_factory=None):
    """项目入口：解析小红书链接，媒体下载统一走 project fetch。返回 Result。"""
    from result import Result

    out_dir = Path(output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    targets = parse_targets(url or "")
    if not targets:
        return Result(False, "not a xiaohongshu note link", False)

    cookie, _profile = read_firefox_cookies("")
    session = Session(cookie)
    target = targets[0]
    note_id = target["value"]
    token = target.get("token", "")
    if target["kind"] == "short":
        note_id, token, _final = resolve_short(session, target["value"])
        if not note_id:
            return Result(False, "short link resolve failed", False)

    note, err = fetch_note(session, note_id, token)
    if not note:
        alt = clipboard_token_for(session, note_id)
        if alt and alt != token:
            note, err = fetch_note(session, note_id, alt)
            if note:
                token = alt
    if not note:
        return Result(False, "note fetch failed: %s" % (err or "unknown"), False)

    # 259/309 是带台标预览流；最多再抓 10 次换干净流
    if note.get("video"):
        best = _pick_stream(note)
        for _ in range(10):
            if best[0] == 1:
                break
            n2, _ = fetch_note(session, note_id, token, force_curl=True)
            if not n2 or not n2.get("video"):
                break
            s2 = _pick_stream(n2)
            if s2 > best:
                note, best = n2, s2

    title, author = human_note(note)
    streams = video_streams(note) if note.get("video") else []
    images = []
    seen_fid: set[str] = set()
    for im in (note.get("imageList") or []):
        if not isinstance(im, dict) or not (im.get("fileId") or im.get("urlDefault")):
            continue
        key = im.get("fileId") or im.get("urlDefault")
        if key in seen_fid:
            continue
        seen_fid.add(key)
        images.append(im)

    _register_site(session)
    print("  route: xiaohongshu  author: %s" % (author or "unknown"), file=sys.stderr)

    if streams:
        best = streams[0]
        quality = (("%dx%d" % (best["width"], best["height"]))
                   if best.get("width") and best.get("height") else "original")
        print("  quality %s  type video" % quality, file=sys.stderr)
        if filename:
            name = Path(filename).name
            if not Path(name).suffix:
                name = name + "." + (best.get("format") or "mp4")
        else:
            name = note_stem(note, title, author, note_id) + "." + (best.get("format") or "mp4")
        dest = out_dir / safe_stem(Path(name).stem, note_id)
        dest = dest.with_name(Path(name).name)
        if dest.exists() and not Path(str(dest) + ".pcdl").exists():
            dest = unique_path(dest)
        res = _run_fetch(best["urls"], out_dir, dest.name, stop=stop,
                         progress_factory=progress_factory)
        if res is None:
            return Result(False, "no video url", False)
        return res

    if not images:
        return Result(False, "no video or image in note", False)

    count = len(images)
    img_dir = out_dir
    if count > 1:
        stem = note_stem(note, title, author, note_id)
        img_dir = unique_path(out_dir / stem, is_dir=True)
        img_dir.mkdir(parents=True, exist_ok=True)
    print("  type images  count %d" % count, file=sys.stderr)

    def work(item):
        i, im = item
        if count > 1:
            base = "%02d" % i
        elif filename:
            base = safe_stem(Path(filename).stem, note_id)
        else:
            base = note_stem(note, title, author, note_id)
        tmp_name = ".%s.download" % base
        res = _run_fetch(image_sources(im), img_dir, tmp_name, stop=stop)
        if res is None or not res.ok:
            return i, None, (res.reason if res else "no image url")
        tmp = img_dir / tmp_name
        ext = sniff_ext(tmp)
        if not ext:
            _cleanup(tmp)
            return i, None, "unknown image format"
        final = img_dir / (base + ext)
        if final.exists():
            final = unique_path(final)
        try:
            tmp.replace(final)
        except OSError as exc:
            _cleanup(tmp)
            return i, None, "save failed: %s" % exc
        return i, final, ""

    with ThreadPoolExecutor(max_workers=min(4, max(1, count))) as pool:
        results = list(pool.map(work, enumerate(images, 1)))

    ok = 0
    fail = 0
    for i, final, msg in sorted(results, key=lambda x: x[0]):
        if final is not None:
            ok += 1
            print("  [%02d/%02d] %s" % (i, count, final.name), file=sys.stderr)
        else:
            fail += 1
            print("  [%02d/%02d] failed: %s" % (i, count, msg), file=sys.stderr)
    if fail:
        return Result(False, "failed %d/%d images" % (fail, count), False)
    return Result(ok > 0, "" if ok else "nothing downloaded", False)

def main(argv: list[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    opts = parse_cli(argv)
    text = opts["input"]
    if not text and not sys.stdin.isatty():
        text = sys.stdin.read().strip()
    if not text:
        text = read_clipboard().strip()
        if text and not opts["quiet"]:
            out("已从剪贴板读取分享口令")
    if not text:
        print(__doc__)
        return 2

    cookie = opts["cookie"].strip()
    if not cookie and opts["cookie_file"]:
        cookie = read_cookie_file(opts["cookie_file"])
    if not cookie and opts["firefox"] is not False:
        fcookie, prof = read_firefox_cookies(opts["firefox_profile"])
        if fcookie:
            cookie = fcookie
            if not opts["quiet"]:
                out(f"已读取火狐登录 Cookie（{prof}）")
        elif opts["firefox"]:
            warn("未在火狐配置中找到小红书 Cookie（请先在火狐登录小红书）")

    raw_targets = parse_targets(text)
    if not raw_targets and opts["input"]:
        # cmd 把分享口令从 | 处拆开时，左边只剩标题文字；改读剪贴板里的完整口令
        clip = read_clipboard().strip()
        clip_targets = parse_targets(clip) if clip else []
        if clip_targets:
            text = clip
            raw_targets = clip_targets
            if not opts["quiet"]:
                out("参数里没有链接，已改用剪贴板口令")
    if not raw_targets:
        warn("没有识别到小红书链接或笔记 ID。")
        return 2

    # cmd 未加引号时，URL 会在 & 处被截断，xsec_token 丢失；
    # 若剪贴板里还留着完整口令，按同一笔记 ID 补齐 token。
    if opts["input"] and any(t["kind"] != "short"
                             and _placeholder_token(t.get("token", ""))
                             for t in raw_targets):
        clip = read_clipboard().strip()
        if clip and clip != text:
            clip_targets = parse_targets(clip)
            for t in raw_targets:
                if t["kind"] == "short" or not _placeholder_token(t.get("token", "")):
                    continue
                for c in clip_targets:
                    if (c["kind"] != "short" and c["value"] == t["value"]
                            and c.get("token")
                            and not _placeholder_token(c["token"])):
                        t["token"] = c["token"]
                        if not opts["quiet"]:
                            out("URL 的 xsec_token 无效/缺失，已从剪贴板补齐")
                        break

    session = Session(cookie)
    if opts["input"] and "&" in text and any(
            t["kind"] != "short" and not t.get("token") for t in raw_targets):
        warn("链接里的 & 被 cmd 当成命令分隔符截断了，xsec_token 已丢失。")
        warn("  请给整个 URL 加双引号，或复制口令后直接运行 x。")
    targets: list[dict] = []
    seen_notes: dict[str, dict] = {}
    failed_codes: list[str] = []
    for t in raw_targets:
        if t["kind"] == "short":
            nid, tok, _ = resolve_short(session, t["value"])
            if not nid:
                failed_codes.append(t["value"])
                continue
        else:
            nid, tok = t["value"], t.get("token", "")
        if nid in seen_notes:
            if tok and not seen_notes[nid]["token"]:
                seen_notes[nid]["token"] = tok
            continue
        item = {"kind": "id", "value": nid, "token": tok}
        seen_notes[nid] = item
        targets.append(item)

    if not targets:
        for u in failed_codes:
            warn(f"短链解析失败：{u}")
        warn("没有解析出有效的笔记。")
        return 2
    if not opts["quiet"]:
        out(f"小红书渠道解析器 · {len(targets)} 个目标")

    success = 0
    for idx, t in enumerate(targets, 1):
        if len(targets) > 1 and not opts["quiet"]:
            out(f"\n── [{idx}/{len(targets)}] ──")
        try:
            if process_target(session, t, opts):
                success += 1
        except KeyboardInterrupt:
            raise
        except Exception as e:
            warn(f"处理失败：{e}")

    if len(targets) > 1 and not opts["quiet"]:
        out(f"\n全部完成：{success}/{len(targets)}")
    return 0 if success == len(targets) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        out("\n已取消")
        raise SystemExit(130)
