#!/usr/bin/env python3
"""抖音分享链接解析与无水印下载（本地 CLI）。

两条解析线路，默认自动选择：

  local —— 本机 Chromium/Chrome 无头打开视频页，抓页面自己发出的
           /aweme/v1/web/aweme/detail/ 响应。里面有 bit_rate 全部档位
           （1080p/720p/540p、h264/h265），不需要任何第三方解析服务。
           抖音网页接口有 Argus 风控（UIFID + a_bogus 签名），纯 HTTP
           复现成本高；用现成浏览器让页面自己签名最稳。

  api   —— 公开解析接口 https://api.bugpk.com/api/douyin?url=...
           返回直链、标题、作者、封面、清晰度，作为没有浏览器时的备用。

命令：
  D.bat <链接|裸ID|分享文案> [-o 目录] [--quality 1080p] [--info] [--cover]
"""

from __future__ import annotations

import argparse
import atexit
import base64
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
CACHE_DIR = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "DouYinChannelsParser"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
UA_MOBILE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

BUGPK_BASE = "https://api.bugpk.com/api/"
API_ENDPOINTS = ["douyin", "short_videos"]
API_TIMEOUT = 12

SHORT_RE = re.compile(r"https?://v\.douyin\.com/[A-Za-z0-9_-]+/?")
SHARE_ID_RE = re.compile(
    r"https?://(?:www\.)?(?:iesdouyin\.com/share/(?:video|note)|douyin\.com/(?:video|note))/(\d{15,20})"
)
BARE_ID_RE = re.compile(r"(?<!\d)(\d{18,20})(?!\d)")
BARE_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{8,20}$")

BAD_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')


class AppError(Exception):
    """可以直接展示给用户的错误。"""


# ---------------------------------------------------------------- HTTP 基础

def http_get(url: str, *, headers: dict | None = None, timeout: float = 15) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise AppError(f"网络请求失败：{exc.reason}") from exc
    except TimeoutError as exc:
        raise AppError("网络请求超时") from exc


# ---------------------------------------------------------------- 链接识别

def normalize_target(text: str) -> tuple[str, str] | None:
    """把分享文案 / 链接 / 裸 ID 归一成 ("url"|"id", 值)。"""
    text = (text or "").strip()
    if not text:
        return None
    m = SHORT_RE.search(text)
    if m:
        return "url", m.group(0)
    m = SHARE_ID_RE.search(text)
    if m:
        return "id", m.group(1)
    m = BARE_ID_RE.search(text)
    if m:
        return "id", m.group(1)
    if (BARE_CODE_RE.match(text)
            and re.search(r"[A-Za-z]", text) and re.search(r"\d", text)):
        return "url", f"https://v.douyin.com/{text}/"
    return None


def coalesce_targets(targets: list[str]) -> list[str]:
    """cmd 不认引号时，分享文案会被空格拆成一堆碎片：能认的留下，其余丢掉。"""
    if len(targets) <= 1:
        return targets
    resolved: list[str] = []
    ignored = 0
    i = 0
    while i < len(targets):
        item = targets[i]
        parsed = normalize_target(item)
        if parsed is None:
            ignored += 1
        if parsed and parsed[0] == "url" and not parsed[1].endswith("/"):
            url = parsed[1]
            # 链接被空格从中间劈开：后面的纯短码碎片直接粘回去
            while (i + 1 < len(targets)
                   and re.fullmatch(r"[A-Za-z0-9_-]+/?", targets[i + 1])
                   and re.search(r"\d", targets[i + 1])):
                merged = normalize_target(url + targets[i + 1])
                if not merged or merged[0] != "url":
                    break
                url = merged[1]
                i += 1
            if normalize_target(url):
                resolved.append(url)
        elif parsed:
            resolved.append(item)
        i += 1
    if resolved:
        if ignored:
            print(f"忽略 {ignored} 个碎片参数")
        return resolved
    joined = " ".join(targets)
    if normalize_target(joined):
        print("参数被空格拆开，按整段文案解析")
        return [joined]
    glued = "".join(targets)
    if normalize_target(glued):
        print("参数被空格拆开，拼接后解析")
        return [glued]
    return [joined]


def resolve_target(kind: str, value: str) -> tuple[str, str]:
    """返回 (aweme_id, 可用于接口的分享地址)。"""
    if kind == "id":
        return value, f"https://www.iesdouyin.com/share/video/{value}/"

    req = urllib.request.Request(value, headers={
        "User-Agent": UA_MOBILE,
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    try:
        with urllib.request.urlopen(req, timeout=9) as resp:
            final = resp.geturl()
            body = resp.read(300_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        final = exc.geturl() if hasattr(exc, "geturl") else value
        body = ""
    except urllib.error.URLError as exc:
        raise AppError(f"短链接解析失败：{exc.reason}") from exc

    for probe in (final, body):
        m = re.search(r"(?:video|note)/(\d{15,20})", probe or "")
        if m:
            return m.group(1), final
    raise AppError("没从链接里找到作品 ID，可能链接已失效")


# ---------------------------------------------------------------- 数据结构

@dataclass
class Candidate:
    urls: list[str]
    height: int = 0
    width: int = 0
    bitrate: int = 0
    h265: bool = False
    label: str = ""
    size: int = 0
    original: bool = False
    codec_known: bool = True

    @property
    def short(self) -> int:
        """清晰度按短边算：1080x1920 的竖屏就是 1080p。"""
        if self.width and self.height:
            return min(self.width, self.height)
        match = re.search(r"(\d{3,4})", self.label or "")
        return int(match.group(1)) if match else 0

    @property
    def level(self) -> int:
        """按抖音档位名归一：normal_540_0 的 576x1024 仍算 540p。"""
        match = re.match(r"(?:normal_|low_|lower_|adapt_low_)?(\d{3,4})",
                         self.label or "")
        if match:
            return int(match.group(1))
        return self.short

    def describe(self) -> str:
        level = self.level
        res = f"{level}p" if level else (self.label or "未知")
        codec = ("h265" if self.h265 else "h264") if self.codec_known else ""
        rate = f"{self.bitrate / 1_000_000:.2f} Mbps" if self.bitrate else ""
        tag = "origin" if self.original else (self.label or "")
        return " ".join(x for x in (res, codec, rate, tag) if x)


@dataclass
class Media:
    aweme_id: str
    desc: str = ""
    author: str = ""
    create_time: int = 0
    duration_ms: int = 0
    width: int = 0
    height: int = 0
    candidates: list[Candidate] = field(default_factory=list)
    images: list[list[str]] = field(default_factory=list)
    cover: list[str] = field(default_factory=list)
    music: dict = field(default_factory=dict)
    source: str = ""
    ua: str = UA
    raw: dict = field(default_factory=dict)


# ---------------------------------------------------------------- 本机浏览器解析

def _winreg_chrome() -> str | None:
    try:
        import winreg
    except ImportError:
        return None
    keys = [
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"),
    ]
    for root, sub in keys:
        try:
            with winreg.OpenKey(root, sub) as k:
                path, _ = winreg.QueryValueEx(k, None)
                path = str(path).strip('"')
                if path and Path(path).exists():
                    return path
        except OSError:
            continue
    return None


def find_chrome(explicit: str | None = None) -> str:
    for value in (explicit, os.environ.get("DOUYIN_CHROME")):
        if value and Path(value).exists():
            return str(Path(value))
    found = _winreg_chrome()
    if found:
        return found
    candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for path in candidates:
        if path.exists():
            return str(path)
    for pattern in ("chrome.exe", "*/current/chrome.exe", "*/current/msedge.exe"):
        for base in (Path(r"E:\Scoop\apps"), Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Edge" / "Application"):
            if not base.exists():
                continue
            for path in sorted(base.glob(pattern)):
                if path.is_file():
                    return str(path)
    raise AppError(
        "没找到 Chrome/Edge。装一个 Chromium 内核浏览器，或用 --source api 走公开接口，"
        "或用 --chrome 指定浏览器路径"
    )


class CDP:
    """最小 Chrome DevTools Protocol 客户端（WebSocket，flatten 模式）。"""

    def __init__(self, url: str):
        import websocket  # websocket-client

        self.ws = websocket.create_connection(url, timeout=5, suppress_origin=True)
        self.next_id = 0
        self.events: list[dict] = []

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass

    def _recv(self, deadline: float) -> dict:
        while True:
            remain = deadline - time.time()
            if remain <= 0:
                raise AppError("浏览器调试通道超时")
            self.ws.settimeout(max(0.05, min(remain, 5)))
            try:
                raw = self.ws.recv()
            except Exception as exc:  # 读超时就继续等，真正的截止时间由 deadline 控制
                if type(exc).__name__ in ("WebSocketTimeoutException", "TimeoutError"):
                    continue
                raise AppError(f"浏览器调试通道异常：{exc}") from exc
            if not raw:
                raise AppError("浏览器调试通道已断开")
            return json.loads(raw)

    def call(self, method: str, params: dict | None = None, session: str | None = None,
             timeout: float = 20) -> dict:
        self.next_id += 1
        msg = {"id": self.next_id, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.ws.send(json.dumps(msg))
        deadline = time.time() + timeout
        while True:
            reply = self._recv(deadline)
            if reply.get("id") == self.next_id:
                if "error" in reply:
                    raise AppError(f"浏览器接口错误：{reply['error'].get('message')}")
                return reply.get("result", {})
            self.events.append(reply)

    def next_event(self, deadline: float) -> dict:
        if self.events:
            return self.events.pop(0)
        return self._recv(deadline)


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=flags, timeout=8)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


_CHROME_PROCS: set[subprocess.Popen] = set()


def _cleanup_chrome() -> None:
    for proc in list(_CHROME_PROCS):
        _kill_tree(proc)


atexit.register(_cleanup_chrome)


def capture_local(aweme_id: str, chrome: str, timeout: float = 20) -> tuple[dict, str]:
    """用无头浏览器打开作品页，抓 /aweme/v1/web/aweme/detail 的响应体。"""
    profile = Path(tempfile.mkdtemp(prefix="dycp-"))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [
            chrome,
            "--headless=new",
            "--disable-gpu",
            "--mute-audio",
            "--hide-scrollbars",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-sync",
            "--remote-debugging-port=0",
            "--remote-allow-origins=*",
            f"--user-data-dir={profile}",
            f"--user-agent={UA}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )
    _CHROME_PROCS.add(proc)
    cdp: CDP | None = None
    try:
        port_file = profile / "DevToolsActivePort"
        deadline = time.time() + 15
        while time.time() < deadline and not port_file.exists():
            if proc.poll() is not None:
                raise AppError("浏览器启动失败（进程已退出）")
            time.sleep(0.1)
        if not port_file.exists():
            raise AppError("浏览器启动超时")
        port, ws_path = port_file.read_text(encoding="utf-8").splitlines()[:2]
        cdp = CDP(f"ws://127.0.0.1:{port}{ws_path}")
        ua = cdp.call("Browser.getVersion").get("userAgent") or UA

        target = cdp.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        session = cdp.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        cdp.call("Network.enable", {"maxTotalBufferSize": 50_000_000,
                                    "maxResourceBufferSize": 30_000_000}, session)
        cdp.call("Page.enable", {}, session)

        watch = time.time() + timeout
        pages = (f"https://www.douyin.com/video/{aweme_id}",
                 f"https://www.douyin.com/note/{aweme_id}")
        for index, page in enumerate(pages):
            page_deadline = min(watch, time.time() + (timeout * 0.65 if index == 0 else timeout * 0.35))
            try:
                cdp.call("Page.navigate", {"url": page}, session)
            except AppError:
                continue
            while time.time() < page_deadline:
                try:
                    event = cdp.next_event(page_deadline)
                except AppError:
                    break
                if event.get("method") != "Network.responseReceived":
                    continue
                params = event["params"]
                url = params["response"]["url"]
                if "/aweme/v1/web/aweme/detail" not in url:
                    continue
                try:
                    body = cdp.call("Network.getResponseBody",
                                    {"requestId": params["requestId"]}, event["sessionId"],
                                    timeout=6)
                except AppError:
                    continue
                text = body.get("body", "")
                if body.get("base64Encoded"):
                    text = base64.b64decode(text).decode("utf-8", "replace")
                data = json.loads(text)
                if data.get("aweme_detail") or data.get("item_list"):
                    return data, ua
        raise AppError("页面没有返回作品数据（可能已删除、仅 App 可见或触发风控）")
    finally:
        if cdp:
            cdp.close()
        _kill_tree(proc)
        _CHROME_PROCS.discard(proc)
        for _ in range(5):
            try:
                shutil.rmtree(profile, ignore_errors=False)
                break
            except OSError:
                time.sleep(0.3)


def media_from_local(data: dict, ua: str) -> Media:
    detail = data.get("aweme_detail")
    if not detail:
        items = data.get("item_list") or []
        detail = items[0] if items else None
    if not detail:
        raise AppError("作品数据为空")

    video = detail.get("video") or {}
    cands: list[Candidate] = []
    for rate in video.get("bit_rate") or []:
        play = rate.get("play_addr") or {}
        urls = [u for u in (play.get("url_list") or []) if u]
        if not urls:
            continue
        cands.append(Candidate(
            urls=urls,
            height=play.get("height") or rate.get("height") or 0,
            width=play.get("width") or rate.get("width") or 0,
            bitrate=rate.get("bit_rate") or 0,
            h265=bool(rate.get("is_h265") or "h265" in (rate.get("gear_name") or "")),
            label=rate.get("gear_name") or "",
        ))
    if not cands:
        play = video.get("play_addr") or {}
        urls = [u for u in (play.get("url_list") or []) if u]
        if urls:
            cands.append(Candidate(urls=urls, height=video.get("height") or 0,
                                   width=video.get("width") or 0))

    images = []
    for img in detail.get("images") or []:
        urls = [u for u in (img.get("url_list") or []) if u]
        if urls:
            images.append({"urls": urls, "live": img.get("video") or {}})

    author = (detail.get("author") or {}).get("nickname") or ""
    cover = ((detail.get("video") or {}).get("cover") or {}).get("url_list") or []
    music = detail.get("music") or {}

    return Media(
        aweme_id=str(detail.get("aweme_id") or ""),
        desc=detail.get("desc") or "",
        author=author,
        create_time=int(detail.get("create_time") or 0),
        duration_ms=int(video.get("duration") or 0),
        width=int(video.get("width") or 0),
        height=int(video.get("height") or 0),
        candidates=cands,
        images=images,
        cover=[u for u in cover if u],
        music=music,
        source="local",
        ua=ua,
        raw=data,
    )


# ---------------------------------------------------------------- 公开接口解析

def fetch_via_api(share_url: str) -> dict:
    last_error = ""
    for endpoint in API_ENDPOINTS:
        url = f"{BUGPK_BASE}{endpoint}?url={urllib.parse.quote(share_url, safe='')}"
        try:
            status, raw = http_get(url, headers={"User-Agent": UA, "Accept": "application/json"},
                                   timeout=API_TIMEOUT)
        except AppError as exc:
            last_error = str(exc)
            continue
        if status != 200:
            last_error = f"HTTP {status}"
            continue
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            last_error = "接口返回的不是 JSON"
            continue
        data = payload.get("data")
        if payload.get("code") == 200 and isinstance(data, dict):
            return data
        last_error = str(payload.get("msg") or payload.get("code"))
    raise AppError(f"公开接口解析失败：{last_error or '未知错误'}")


def media_from_api(data: dict) -> Media:
    duration_s = float(data.get("duration") or 0)
    duration_ms = int(round(duration_s * 1000))

    def real_bitrate(size, fallback=0) -> int:
        if size and duration_s > 0:
            return int(size * 8 / duration_s)
        return int(fallback or 0)

    cands: list[Candidate] = []
    urls = [data["url"]] if data.get("url") else []
    if urls:
        size = int(data.get("size") or 0)
        cands.append(Candidate(
            urls=urls,
            height=int(data.get("height") or 0),
            width=int(data.get("width") or 0),
            bitrate=real_bitrate(size, data.get("bit_rate")),
            label=str(data.get("quality") or "original"),
            size=size,
            original=True,
            codec_known=False,
        ))
    for item in data.get("video_backup") or []:
        if not item.get("url"):
            continue
        size = int(item.get("size") or 0)
        cands.append(Candidate(
            urls=[item["url"]],
            height=int(item.get("height") or 0),
            width=int(item.get("width") or 0),
            bitrate=real_bitrate(size, item.get("bit_rate")),
            h265="h265" in str(item.get("codec") or item.get("label") or "").lower(),
            label=str(item.get("gear_name") or item.get("quality") or ""),
            size=size,
            codec_known=bool(item.get("codec")),
        ))

    images = []
    for img in data.get("images") or []:
        link = img.get("url") if isinstance(img, dict) else img
        if link:
            images.append({"urls": [link], "live": img.get("live_photo") if isinstance(img, dict) else {}})

    author = (data.get("author") or {}).get("name") or ""
    cover = [data["cover"]] if data.get("cover") else []
    return Media(
        aweme_id=str((data.get("extra") or {}).get("aweme_id") or ""),
        desc=data.get("desc") or data.get("title") or "",
        author=author,
        create_time=int(data.get("create_time") or 0),
        duration_ms=duration_ms,
        width=int(data.get("width") or 0),
        height=int(data.get("height") or 0),
        candidates=cands,
        images=images,
        cover=cover,
        music=data.get("music") or {},
        source="api",
        ua=UA,
        raw=data,
    )


# ---------------------------------------------------------------- 并发解析

def _quality_key(media: Media, quality: str = "best") -> tuple[int, int]:
    try:
        cand = select_candidate(media, quality)
    except AppError:
        return (0, 0)
    return (cand.level, cand.bitrate)


def _quality_text(media: Media, quality: str = "best") -> str:
    try:
        cand = select_candidate(media, quality)
    except AppError:
        return "无视频"
    return f"{cand.level}p {cand.bitrate / 1_000_000:.2f}Mbps"


def _needs_slow_api(media: Media, quality: str) -> bool:
    """本地只拿到低码率转码档时，值得为接口多等一会儿。"""
    if quality == "original" and not any(c.original for c in media.candidates):
        return True
    try:
        cand = select_candidate(media, quality)
    except AppError:
        return False
    for level, bar in ((2160, 4_000_000), (1440, 2_500_000), (1080, 1_800_000)):
        if cand.level >= level:
            return cand.bitrate < bar
    return False


def fetch_race(aweme_id: str, share_url: str, chrome: str, quality: str = "best",
               local_budget: float = 20, api_budget: float = 8) -> Media:
    """本地浏览器和公开接口同时跑，谁的质量高用谁；接口慢就不等它。"""
    import queue
    import threading

    results: dict[str, Media] = {}
    errors: dict[str, str] = {}
    box: queue.Queue = queue.Queue()

    def worker(name: str, func) -> None:
        try:
            box.put((name, func(), None))
        except BaseException as exc:  # noqa: BLE001 - 线程里只回传原因
            box.put((name, None, str(exc) if isinstance(exc, AppError) else f"{type(exc).__name__}: {exc}"))

    jobs = [
        ("local", lambda: media_from_local(*capture_local(aweme_id, chrome, timeout=16))),
        ("api", lambda: media_from_api(fetch_via_api(share_url))),
    ]
    for name, func in jobs:
        threading.Thread(target=worker, args=(name, func), daemon=True).start()

    started = time.time()
    local_deadline = started + local_budget
    api_deadline = started + api_budget
    while True:
        now = time.time()
        local_pending = "local" not in results and "local" not in errors
        api_pending = "api" not in results and "api" not in errors
        if not local_pending and not api_pending:
            break
        if now >= local_deadline:
            break
        if not local_pending and (not api_pending or now >= api_deadline):
            break
        wait = local_deadline - now
        if api_pending and now < api_deadline:
            wait = min(wait, api_deadline - now)
        try:
            name, media, error = box.get(timeout=max(0.05, wait))
        except queue.Empty:
            continue
        if error is not None:
            errors[name] = error
        else:
            results[name] = media
            if (name == "local" and "api" not in results and "api" not in errors
                    and _needs_slow_api(media, quality)):
                api_deadline = max(api_deadline, started + 18)

    local_media = results.get("local")
    api_media = results.get("api")
    if not local_media and not api_media:
        reason = "；".join(
            f"{'本地' if key == 'local' else '接口'}：{value}" for key, value in errors.items()
        )
        raise AppError("两条线路都失败" + (f"（{reason}）" if reason else ""))
    if local_media and api_media:
        use_api = _quality_key(api_media, quality) > _quality_key(local_media, quality)
        print(f"  线路：本地 {_quality_text(local_media, quality)} / 接口 {_quality_text(api_media, quality)}"
              f" → 用{'接口' if use_api else '本地'}")
        return api_media if use_api else local_media
    if local_media:
        if "api" in errors:
            print(f"  线路：本地浏览器（接口：{errors['api']}）")
        elif "api" not in results:
            print(f"  线路：本地浏览器（接口未在 {api_deadline - started:.0f} 秒内返回）")
        else:
            print("  线路：本地浏览器")
        return local_media
    print("  线路：公开接口")
    return api_media


# ---------------------------------------------------------------- 清晰度选择

def select_candidate(media: Media, quality: str) -> Candidate:
    cands = [c for c in media.candidates if c.urls]
    if not cands:
        raise AppError("没有可用视频直链（可能是图文作品，请用 --info 查看）")

    quality = (quality or "best").lower()
    if quality in ("best", "original"):
        if quality == "original":
            originals = [c for c in cands if c.original]
            if originals:
                return max(originals, key=lambda c: (c.level, c.bitrate))
        top = max(c.level for c in cands)
        pool = [c for c in cands if c.level >= top]
        best = max(pool, key=lambda c: c.bitrate)
        h264 = [c for c in pool if not c.h265]
        if h264:
            best_h264 = max(h264, key=lambda c: c.bitrate)
            # 同档位优先 h264，但 h265 码率明显更高（原画）时选 h265
            if best_h264.bitrate >= best.bitrate * 0.8:
                return best_h264
        return best

    if quality in ("h264", "h265"):
        want_h265 = quality == "h265"
        pool = [c for c in cands if c.h265 == want_h265] or cands
        top = max(c.level for c in pool)
        pool = [c for c in pool if c.level >= top]
        return max(pool, key=lambda c: c.bitrate)

    match = re.match(r"^(\d{3,4})p?$", quality)
    if not match:
        raise AppError(f"不认识的清晰度：{quality}（可用 best/original/2160p/1440p/1080p/720p/540p/h264/h265）")
    target = int(match.group(1))
    below = [c for c in cands if c.level and c.level <= target + 1]
    if below:
        top = max(c.level for c in below)
        pool = [c for c in below if c.level >= top]
        h264 = [c for c in pool if not c.h265]
        return max(h264 or pool, key=lambda c: c.bitrate)
    return min(cands, key=lambda c: c.level)


# ---------------------------------------------------------------- 下载

def _human_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.1f}{unit}" if unit != "B" else f"{int(size)}B"
        size /= 1024
    return f"{size:.1f}GB"


def _make_request(url: str, ua: str, referer: str, *, byte_range: str | None = None):
    headers = {"User-Agent": ua, "Referer": referer, "Accept": "*/*"}
    if byte_range:
        headers["Range"] = byte_range
    return urllib.request.Request(url, headers=headers)


def _draw_progress(label: str, done: float, total: int, started: float, last: list[float]) -> None:
    now = time.time()
    if now - last[0] < 0.15:
        return
    last[0] = now
    speed = done / max(now - started, 0.001)
    if total:
        text = (f"  {label} {done * 100 / total:5.1f}%  "
                f"{_human_size(done)}/{_human_size(total)}  {_human_size(speed)}/s")
    else:
        text = f"  {label} {_human_size(done)}  {_human_size(speed)}/s"
    sys.stdout.write("\r" + text.ljust(64))
    sys.stdout.flush()


def _clear_progress() -> None:
    sys.stdout.write("\r" + " " * 64 + "\r")
    sys.stdout.flush()


def _cleanup_parts(tmp: Path) -> None:
    tmp.unlink(missing_ok=True)
    for part in tmp.parent.glob(tmp.name + ".*"):
        part.unlink(missing_ok=True)


def _single_stream(resp, fh, total: int, label: str, started: float, last: list[float]) -> int:
    done = 0
    while True:
        chunk = resp.read(256 * 1024)
        if not chunk:
            return done
        fh.write(chunk)
        done += len(chunk)
        _draw_progress(label, done, total, started, last)


def _range_total(url: str, ua: str, referer: str) -> int:
    """用 1 字节 Range 探一下服务端支不支持分段，返回文件总长。"""
    try:
        req = _make_request(url, ua, referer, byte_range="bytes=0-0")
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 206:
                return 0
            match = re.search(r"/(\d+)\s*$", resp.headers.get("Content-Range") or "")
            resp.read(2)
            return int(match.group(1)) if match else 0
    except Exception:  # noqa: BLE001 - 探路失败就当不支持
        return 0


def _fetch_range(url: str, start: int, end: int, path: Path, ua: str, referer: str, state) -> None:
    stop, lock, done = state
    for attempt in range(3):
        if stop.is_set():
            return
        have = path.stat().st_size if path.exists() else 0
        if have > end - start:
            return
        try:
            req = _make_request(url, ua, referer, byte_range=f"bytes={start + have}-{end}")
            with urllib.request.urlopen(req, timeout=20) as resp:
                if resp.status != 206:
                    raise AppError(f"HTTP {resp.status}")
                with open(path, "ab") as fh:
                    while not stop.is_set():
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        with lock:
                            done[0] += len(chunk)
            if path.stat().st_size == end - start + 1:
                return
        except Exception:  # noqa: BLE001 - 断线重试，三次后交给上层
            if stop.is_set():
                return
            if attempt == 2:
                raise
            time.sleep(0.4 * (attempt + 1))


def _fetch_range_guard(url: str, start: int, end: int, path: Path, ua: str, referer: str,
                       state, errors: list[Exception]) -> None:
    try:
        _fetch_range(url, start, end, path, ua, referer, state)
    except Exception as exc:  # noqa: BLE001 - 线程里的异常交给主线程判断
        errors.append(exc)


def _parallel_download(url: str, tmp: Path, total: int, label: str, ua: str, referer: str) -> None:
    workers = 8 if total >= 256 * 1024 * 1024 else 6
    step = (total + workers - 1) // workers
    stop = threading.Event()
    lock = threading.Lock()
    done = [0]
    errors: list[Exception] = []
    threads: list[threading.Thread] = []
    parts: list[tuple[Path, int]] = []
    try:
        for i in range(workers):
            start = i * step
            if start >= total:
                break
            end = min(total, start + step) - 1
            part = tmp.with_name(f"{tmp.name}.{i}")
            parts.append((part, end - start + 1))
            thread = threading.Thread(target=_fetch_range_guard, daemon=True,
                                      args=(url, start, end, part, ua, referer,
                                            (stop, lock, done), errors))
            thread.start()
            threads.append(thread)

        started = time.time()
        last = [0.0]
        while any(t.is_alive() for t in threads):
            with lock:
                current = done[0]
            _draw_progress(label, current, total, started, last)
            time.sleep(0.1)
        for thread in threads:
            thread.join()
        if errors:
            raise AppError(f"分段下载失败：{errors[0]}")
        for part, expected in parts:
            if not part.exists() or part.stat().st_size != expected:
                raise AppError(f"分段不完整（{part.name}）")

        with open(tmp, "wb") as out:
            for part, _ in parts:
                with open(part, "rb") as src:
                    shutil.copyfileobj(src, out, 1024 * 1024)
    except BaseException:
        stop.set()
        for thread in threads:
            thread.join(timeout=2)
        raise
    finally:
        for part, _ in parts:
            part.unlink(missing_ok=True)


def download_file(urls: list[str], dest: Path, *, referer: str, ua: str, label: str = "") -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    errors: list[str] = []
    for url in urls:
        try:
            resp = urllib.request.urlopen(_make_request(url, ua, referer), timeout=20)
            if resp.status != 200:
                resp.close()
                raise AppError(f"HTTP {resp.status}")
            total = int(resp.headers.get("Content-Length") or 0)

            if total >= 64 * 1024 * 1024 and _range_total(url, ua, referer) == total:
                resp.close()
                try:
                    _parallel_download(url, tmp, total, label, ua, referer)
                except (AppError, OSError, TimeoutError):
                    _clear_progress()
                    _cleanup_parts(tmp)
                    resp = urllib.request.urlopen(_make_request(url, ua, referer), timeout=20)
                    total = int(resp.headers.get("Content-Length") or 0)
                    started = time.time()
                    last = [0.0]
                    with open(tmp, "wb") as fh:
                        done = _single_stream(resp, fh, total, label, started, last)
                    resp.close()
                    if total and done != total:
                        raise AppError(f"下载不完整（{done}/{total}）")
            else:
                started = time.time()
                last = [0.0]
                with open(tmp, "wb") as fh:
                    done = _single_stream(resp, fh, total, label, started, last)
                resp.close()
                if total and done != total:
                    raise AppError(f"下载不完整（{done}/{total}）")
            _clear_progress()

            with open(tmp, "rb") as fh:
                head = fh.read(64)
            if b"ftyp" not in head:
                raise AppError("下载到的不是 MP4（可能被风控拦截）")
            if total and tmp.stat().st_size != total:
                raise AppError(f"文件大小不符（{tmp.stat().st_size}/{total}）")
            if dest.exists():
                dest = unique_path(dest)
            tmp.replace(dest)
            return dest
        except KeyboardInterrupt:
            _clear_progress()
            _cleanup_parts(tmp)
            raise
        except (AppError, urllib.error.URLError, TimeoutError, OSError) as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            _cleanup_parts(tmp)
            continue
    raise AppError("所有直链都下载失败：" + "；".join(errors[:3]))


def download_image(urls: list[str], dest_dir: Path, index: int, *, referer: str, ua: str) -> Path | None:
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Referer": referer})
            with urllib.request.urlopen(req, timeout=20) as resp:
                if resp.status != 200:
                    continue
                kind = resp.headers.get("Content-Type", "")
                data = resp.read()
            if len(data) < 100:
                continue
            ext = ".jpg"
            if "png" in kind or data[:4] == b"\x89PNG":
                ext = ".png"
            elif "webp" in kind or data[8:12] == b"WEBP":
                ext = ".webp"
            elif data[:3] == b"\xff\xd8\xff":
                ext = ".jpg"
            dest = dest_dir / f"{index:02d}{ext}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            return dest
        except (urllib.error.URLError, TimeoutError, OSError):
            continue
    return None


# ---------------------------------------------------------------- 命名

def safe_name(text: str, limit: int = 40) -> str:
    value = BAD_CHARS.sub(" ", text or "")
    value = re.sub(r"\s+", " ", value).strip(" .")
    if len(value) > limit:
        cut = value[:limit]
        match = re.search(r"(.+?)[，。！？、,.!?;；:：\s][^，。！？、,.!?;；:：\s]*$", cut)
        if match and len(match.group(1)) >= limit * 0.5:
            cut = match.group(1)
        value = cut.rstrip(" .，。！？、;；:：")
    return value


def short_title(desc: str) -> str:
    for line in (desc or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if re.fullmatch(r"\d{4}[.\-/]\d{1,2}[.\-/]\d{1,2}", line):
            continue
        # 抖音文案经常整行都是 #标签，标签本身就是标题，去掉 # 保留文字
        text = re.sub(r"[#＃]+", " ", line)
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            return safe_name(text, 40)
    return ""


def unique_path(path: Path, tag: str = "dy") -> Path:
    if not path.exists():
        return path
    if path.suffix:
        stem, suffix = path.stem, path.suffix
    else:
        stem, suffix = path.name, ""
    stem = re.sub(rf"-{tag}\d+$", "", stem)
    index = 1
    while True:
        candidate = path.with_name(f"{stem}-{tag}{index}{suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def build_base_name(media: Media) -> str:
    author = safe_name(media.author, 20) or "抖音"
    title = short_title(media.desc)
    date = ""
    if media.create_time:
        try:
            date = _dt.datetime.fromtimestamp(media.create_time).strftime("%Y.%m.%d")
        except (OverflowError, OSError, ValueError):
            date = ""
    name = "-".join(part for part in (author, title, date) if part)
    return name or f"douyin-{media.aweme_id}"


# ---------------------------------------------------------------- 展示

def print_media(media: Media, chosen: Candidate | None = None, show_all: bool = False) -> None:
    desc = (media.desc or "").replace("\n", " ").strip()
    print(f"作品：{desc[:80] or '(无文案)'}")
    print(f"作者：{media.author or '未知'}")
    if media.create_time:
        print("发布：" + _dt.datetime.fromtimestamp(media.create_time).strftime("%Y.%m.%d %H:%M"))
    if media.duration_ms:
        seconds = round(media.duration_ms / 1000)
        print(f"时长：{seconds // 60:02d}:{seconds % 60:02d}  画面：{media.width}x{media.height}")
    if media.images:
        print(f"类型：图文 {len(media.images)} 张")
    if chosen:
        print("选中：" + chosen.describe())
    if show_all:
        for cand in media.candidates:
            print("  - " + cand.describe())


# ---------------------------------------------------------------- 主流程

def parse_one(target: str, args, index: int = 0, total: int = 0) -> list[Path]:
    spec = normalize_target(target)
    if not spec:
        raise AppError("不认识这个输入（要分享链接、v.douyin.com 短链、裸 ID 或整段分享文案）")

    prefix = f"[{index}/{total}] " if total > 1 else ""
    aweme_id, share_url = resolve_target(*spec)
    print(f"{prefix}解析：{aweme_id}")

    source = args.source
    note_hint = any("/note/" in text for text in (target, share_url))
    if source == "auto" and note_hint:
        # 图文页不会请求 aweme/detail，浏览器线路抓不到；直接走公开接口
        source = "api"
    if source == "local":
        print("  本地浏览器解析…")
        media = media_from_local(*capture_local(aweme_id, find_chrome(args.chrome)))
    elif source == "api":
        print("  公开接口解析…")
        media = media_from_api(fetch_via_api(share_url))
    else:
        print("  本地 + 接口并发解析…")
        try:
            chrome = find_chrome(args.chrome)
        except AppError as exc:
            print(f"  找不到浏览器（{exc}），只走公开接口")
            media = media_from_api(fetch_via_api(share_url))
        else:
            media = fetch_race(aweme_id, share_url, chrome, quality=args.quality)

    if args.dump:
        out = Path("douyin-info.json")
        out.write_text(json.dumps(media.raw, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  原始数据：{out.resolve()}")

    chosen = None
    if media.candidates:
        chosen = select_candidate(media, args.quality)
    print_media(media, chosen, show_all=args.info)
    if args.info:
        return []

    out_dir = Path(args.out or ".").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    base = build_base_name(media)
    referer = "https://www.douyin.com/"
    saved: list[Path] = []
    started = time.time()

    if args.skip_existing:
        existing = out_dir / base if media.images else out_dir / f"{base}.mp4"
        if existing.exists():
            print(f"跳过：已存在 {existing.name}")
            return []

    if media.images:
        folder = unique_path(out_dir / base)
        folder.mkdir(parents=True, exist_ok=True)
        print(f"下载：图文 {len(media.images)} 张")
        for i, img in enumerate(media.images, 1):
            path = download_image(img["urls"], folder, i, referer=referer, ua=media.ua)
            if path:
                saved.append(path)
        print(f"完成：{len(saved)} 张 → {folder}  耗时：{time.time() - started:.1f}秒")
        return saved

    if not chosen:
        raise AppError("没有可下载的视频")

    print(f"下载：{chosen.describe()}")
    dest = download_file(chosen.urls, out_dir / f"{base}.mp4", referer=referer,
                         ua=media.ua, label="视频")
    saved.append(dest)
    if args.cover and media.cover:
        cover = download_image(media.cover, out_dir, 0, referer=referer, ua=media.ua)
        if cover:
            target_cover = unique_path(out_dir / f"{base}-cover{cover.suffix}")
            cover.replace(target_cover)
            saved.append(target_cover)
    size = sum(p.stat().st_size for p in saved if p.is_file())
    print(f"完成：{_human_size(size)} → {dest}  耗时：{time.time() - started:.1f}秒")
    return saved


def read_batch(path: str) -> list[str]:
    if path == "-":
        lines = sys.stdin.read().splitlines()
    else:
        lines = Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines()
    targets = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if normalize_target(line):
            targets.append(line)
    return targets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="D.bat",
        description="抖音分享链接解析 + 无水印下载（最高清晰度）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  D.bat https://v.douyin.com/Rcf2MSysYZ0/\n"
            "  D.bat Rcf2MSysYZ0\n"
            "  D.bat \"1.53 复制打开抖音…… https://v.douyin.com/xxxx/……\"\n"
            "  D.bat 1.53 复制打开抖音…… https://v.douyin.com/xxxx/……   （不加引号也行，碎片自动忽略）\n"
            "  D.bat --info <链接>          只看信息\n"
            "  D.bat --source api <链接>    没有浏览器时走公开接口\n"
            "  D.bat -f links.txt -o D:\\视频\n"
        ),
    )
    parser.add_argument("targets", nargs="*", help="分享链接 / 短链 / 裸 ID / 整段分享文案")
    parser.add_argument("-o", "--out", help="下载目录（默认当前目录）")
    parser.add_argument("-f", "--file", help="批量清单文件，一行一个链接（- 表示 stdin）")
    parser.add_argument("--quality", default="best",
                        help="best/original/2160p/1440p/1080p/720p/540p/h264/h265（默认 best）")
    parser.add_argument("--source", default="auto", choices=["auto", "local", "api"],
                        help="解析线路：auto=先本地浏览器再公开接口（默认）")
    parser.add_argument("--chrome", help="Chrome/Edge 可执行文件路径")
    parser.add_argument("--info", action="store_true", help="只解析打印信息，不下载")
    parser.add_argument("--cover", action="store_true", help="顺带保存封面")
    parser.add_argument("--dump", action="store_true",
                        help="把解析到的原始 JSON 存成 douyin-info.json")
    parser.add_argument("--skip-existing", action="store_true", help="同名已存在就跳过")
    parser.add_argument("--ignore-errors", action="store_true", help="批量时单条失败不中断")
    args = parser.parse_args(argv)
    if args.file:
        args.skip_existing = True

    targets = coalesce_targets(list(args.targets))
    if args.file:
        targets += read_batch(args.file)
    if not targets:
        parser.print_help(sys.stdout)
        return 2

    failed: list[str] = []
    done = 0
    for i, target in enumerate(targets, 1):
        try:
            saved = parse_one(target, args, i, len(targets))
            done += len([p for p in saved if p.exists()])
        except KeyboardInterrupt:
            print("\n已取消")
            return 130
        except AppError as exc:
            failed.append(f"{target[:60]} → {exc}")
            if len(targets) > 1:
                print(f"失败：{exc}")
            if not args.ignore_errors and len(targets) == 1:
                break
        except Exception as exc:  # noqa: BLE001 - 给用户的兜底信息
            failed.append(f"{target[:60]} → {type(exc).__name__}: {exc}")
            if len(targets) > 1:
                print(f"失败：{type(exc).__name__}: {exc}")
            if not args.ignore_errors and len(targets) == 1:
                break
    if len(targets) > 1:
        print(f"\n完成：{done} 个文件")
    if failed:
        if len(targets) == 1:
            print("失败：" + failed[0].split(" → ", 1)[-1])
        else:
            print("失败清单：")
            for item in failed:
                print("  - " + item)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())


# ---------------------------------------------------------------- 项目统一入口

import urllib.parse as _urlparse


def is_douyin(url: str) -> bool:
    host = (_urlparse.urlparse(url or "").hostname or "").lower()
    return (host == "douyin.com" or host.endswith(".douyin.com")
            or host == "iesdouyin.com" or host.endswith(".iesdouyin.com"))


matches = is_douyin


def _register_site(urls: list[str]) -> None:
    from transport import curl_session
    for u in urls:
        host = (_urlparse.urlparse(u).hostname or "").lower()
        if host:
            curl_session.set_site_headers(
                host, {"Referer": "https://www.douyin.com/", "Accept": "*/*"})


def _run_fetch(urls: list[str], out_dir: Path, name: str, stop=None,
               progress_factory=None):
    from fetch.download import fetch
    urls = [u for u in urls if u]
    if not urls:
        return None
    _register_site(urls)
    bar = progress_factory() if progress_factory else None
    try:
        return fetch(urls[0], str(out_dir), filename=name,
                     progress=bar, stop=stop, candidates=urls)
    finally:
        if bar is not None and hasattr(bar, "finish"):
            bar.finish()


def download(url: str, output_dir: str, filename: str | None = None,
             stop=None, progress_factory=None):
    """项目入口：解析抖音链接，媒体下载统一走 project fetch。返回 Result。"""
    from result import Result

    out_dir = Path(output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    spec = normalize_target(url or "")
    if not spec:
        return Result(False, "not a douyin link", False)

    aweme_id, share_url = resolve_target(*spec)
    note_hint = "/note/" in (url or "") or "/note/" in (share_url or "")
    quality = "best"

    if note_hint:
        media = media_from_api(fetch_via_api(share_url))
    else:
        try:
            chrome = find_chrome(None)
        except AppError:
            media = media_from_api(fetch_via_api(share_url))
        else:
            try:
                media = fetch_race(aweme_id, share_url, chrome, quality=quality)
            except AppError:
                media = media_from_api(fetch_via_api(share_url))

    if media.candidates:
        chosen = select_candidate(media, quality)
    else:
        chosen = None

    print("  route: douyin  author: %s" % (media.author or "unknown"),
          file=sys.stderr)

    if media.images and not chosen:
        stem = filename or build_base_name(media)
        folder = unique_path(out_dir / stem)
        folder.mkdir(parents=True, exist_ok=True)
        ok = 0
        for i, img in enumerate(media.images, 1):
            res = _run_fetch(img.get("urls") or [], folder, "%02d.jpg" % i,
                             stop=stop, progress_factory=progress_factory)
            if res is not None and res.ok:
                ok += 1
        if ok == 0:
            return Result(False, "no image downloaded", False)
        return Result(True, "", False)

    if chosen is None:
        return Result(False, "no downloadable video", False)

    quality_text = "%dp" % chosen.level if chosen.level else (chosen.label or "original")
    if chosen.bitrate:
        quality_text += " %.2fMbps" % (chosen.bitrate / 1_000_000)
    print("  quality %s  type video" % quality_text, file=sys.stderr)

    if filename:
        name = Path(filename).name
        if not Path(name).suffix:
            name += ".mp4"
    else:
        name = build_base_name(media) + ".mp4"
    dest = out_dir / name
    if dest.exists() and not Path(str(dest) + ".pcdl").exists():
        dest = unique_path(dest)

    res = _run_fetch(chosen.urls, out_dir, dest.name, stop=stop,
                     progress_factory=progress_factory)
    if res is None:
        return Result(False, "no video url", False)
    return res
