# core/wechat_channels.py - 微信视频号分享链接解析与下载
#
# 解析逻辑复用 E:\Env\Scripts\WeChatChannelsParser（bugpk 公开接口 / 元宝线路），
# 字节传输交给 core/download.py 的 fetch —— 分段下载、判死、续传与其它文件同一条路径。
# 依据（WeChatChannelsParser/README.md + main.py，端到端实测通过，非凭记忆）：
#   - bugpk 公开接口：https://api.bugpk.com/api/wxsph（优先，需 Referer: swdsky.com）
#     与 /api/short_videos（备用）；返回 data.url / video_backup[].url / title / author / cover。
#   - 元宝线路：yuanbao get_parse_result 拿 token/eid -> 视频号 get_feed_info 拿 videoUrl。
#   - 直链 finder.video.qq.com/.../stodownload 是普通 GET，无需解密。
#
# 与 WeChatChannelsParser 的差异：HTTP 层改用 pycurl（curl_session，同一套 UA/Cookie/DoH），
# 下载不再用 urllib 的 .part 单连接，交给 fetch（分段/持久/续传）。
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import pycurl

from transport import curl_session
from result import Result
from utils import firefox_cookies
from utils.file_handler import FileHandler

YUANBAO_ORIGIN = "https://yuanbao.tencent.com"
YUANBAO_PARSE = YUANBAO_ORIGIN + "/api/weixin/get_parse_result"
PREVIEW = "https://channels.weixin.qq.com/finder-preview"
FEED_INFO = PREVIEW + "/api/feed/get_feed_info"

BUGPK_BASE = "https://api.bugpk.com/api/"
BUGPK_ENDPOINTS = [
    ("wxsph", {"Referer": "https://www.swdsky.com/", "Origin": "https://www.swdsky.com/"}),
    ("short_videos", {}),
]

SPH_RE = re.compile(r"https?://weixin\.qq\.com/sph/([A-Za-z0-9_-]+)")
BARE_ID_RE = re.compile(r"^([A-Za-z0-9_-]{6,})$")

HOME_DIR = Path.home() / ".wechat-channels"
APP_DIR = Path(__file__).resolve().parent.parent


class ChannelsError(Exception):
    """可以直接展示给用户的错误。"""


# ---------------- HTTP（pycurl，与项目同一套网络栈） ----------------

def _decode_json(raw: bytes):
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _json(method: str, url: str, headers: dict | None = None, payload: dict | None = None,
          cookie: str | None = None, timeout: float = 60) -> tuple[int, dict | None]:
    """一次 JSON API 请求。返回 (status, dict|None)；status<0 表示链路错误（连接/超时）。

    不走 curl_session.prepare()：视频号 API 用不到项目的 Cookie 库 / 指纹头 / cf_clearance，
    prepare 会首次初始化 CookieManager（PRAGMA 检查 + 清过期 + 备份），白加一笔启动开销。
    这里只要 configure() 的 UA / 超时 / TLS / 压缩，请求头和 Cookie 由调用方精确给。
    """
    curl = curl_session.new_curl()
    buf: list[bytes] = []
    try:
        curl.setopt(pycurl.URL, url)
        curl.setopt(pycurl.TIMEOUT, timeout)
        curl.setopt(pycurl.WRITEFUNCTION, lambda d: (buf.append(d), len(d))[1])
        if method == "POST" and payload is not None:
            curl.setopt(pycurl.POSTFIELDS, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        if headers:
            curl.setopt(pycurl.HTTPHEADER, ["%s: %s" % (k, v) for k, v in headers.items()])
        if cookie:
            curl.setopt(pycurl.COOKIE, cookie)
        curl.perform()
        return curl.getinfo(pycurl.RESPONSE_CODE), _decode_json(b"".join(buf))
    except pycurl.error:
        return -1, None
    finally:
        curl.close()


# ---------------- 链接识别 ----------------

def is_wechat_channels(url: str) -> bool:
    """sph 分享链接或裸视频号短 ID（排除 B 站 BV 号）"""
    text = (url or "").strip()
    if SPH_RE.search(text):
        return True
    bare = BARE_ID_RE.match(text)
    return bool(bare) and not bare.group(1).lower().startswith("bv")


def _extract_links(items: list[str]) -> list[str]:
    found: list[str] = []
    for item in items:
        item = (item or "").strip().strip('"').strip("'")
        hits = SPH_RE.findall(item)
        if hits:
            found += ["https://weixin.qq.com/sph/" + h for h in hits]
            continue
        bare = BARE_ID_RE.match(item)
        if bare and not item.lower().startswith("http"):
            found.append("https://weixin.qq.com/sph/" + bare.group(1))
            continue
        raise ChannelsError("unrecognized link: %s (need https://weixin.qq.com/sph/...)" % item[:80])
    unique: list[str] = []
    for link in found:
        if link not in unique:
            unique.append(link)
    if not unique:
        raise ChannelsError("no wechat channel link found")
    return unique


# ---------------- 元宝凭据（可选） ----------------

def _normalize_cookie(text: str) -> str:
    text = text.strip()
    if text.lower().startswith("cookie:"):
        text = text[7:]
    text = re.sub(r"[\r\n]+", " ", text)
    pairs = []
    for part in text.split(";"):
        part = part.strip()
        if part and "=" in part:
            pairs.append(part)
    return "; ".join(pairs)


def _check_cookie(cookie: str) -> None:
    names = {p.split("=", 1)[0].strip() for p in cookie.split(";") if "=" in p}
    missing = [n for n in ("hy_user", "hy_token") if n not in names]
    if missing:
        raise ChannelsError("yuanbao cookie missing: %s" % " and ".join(missing))


def _find_auth() -> tuple[str, dict] | None:
    """元宝 Cookie：auth.json / cookie.txt / Firefox 本地 cookies.sqlite，都取不到返回 None"""
    for path in (APP_DIR / "auth.json", HOME_DIR / "auth.json"):
        if not path.is_file():
            continue
        try:
            cfg = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise ChannelsError("bad credential file: %s" % path) from exc
        cookie = _normalize_cookie(str(cfg.get("cookie") or ""))
        _check_cookie(cookie)
        headers = cfg.get("headers")
        extra = {str(k).lower(): str(v) for k, v in headers.items()} \
            if isinstance(headers, dict) else {}
        return cookie, extra

    for path in (APP_DIR / "cookie.txt", HOME_DIR / "cookie.txt"):
        if path.is_file():
            cookie = _normalize_cookie(path.read_text(encoding="utf-8-sig", errors="replace"))
            _check_cookie(cookie)
            return cookie, {}

    try:
        cookies, _ = firefox_cookies.cookies_for_host("yuanbao.tencent.com")
    except Exception:
        cookies = {}
    if cookies and {"hy_user", "hy_token"} <= set(cookies):
        cookie = "; ".join("%s=%s" % (k, v) for k, v in cookies.items())
        return cookie, {}
    return None


# ---------------- 线路 A：公开解析接口 ----------------

def _object_field(data: dict, key: str) -> dict:
    value = data.get(key)
    return value if isinstance(value, dict) else {}


def _pick_backup(backups: list, quality: str) -> tuple[str | None, str]:
    items = [b for b in backups if isinstance(b, dict) and isinstance(b.get("url"), str)]
    if quality and quality != "best":
        for item in items:
            label = str(item.get("label") or item.get("quality") or "")
            if quality.lower() in label.lower():
                return item["url"], label
    if items:
        return items[0]["url"], str(items[0].get("label") or items[0].get("quality") or "")
    return None, ""


def _resolve_bugpk(link: str, quality: str, timeout: float) -> dict:
    errors: list[str] = []
    for index, (endpoint, extra) in enumerate(BUGPK_ENDPOINTS):
        if index:
            time.sleep(1.2)      # 公开接口有频率限制，串行退避
        url = BUGPK_BASE + endpoint + "?url=" + quote(link, safe="")
        headers = {"Accept": "application/json"}
        headers.update(extra)
        for attempt in range(2):
            status, payload = _json("GET", url, headers=headers, timeout=min(timeout, 25))
            if status < 0:
                errors.append("%s: network error" % endpoint)
                break
            if payload is None:
                errors.append("%s: non-JSON (HTTP %s)" % (endpoint, status))
                time.sleep(1.5 * (attempt + 1))
                continue
            code = str(payload.get("code", ""))
            if code not in ("0", "200"):
                errors.append("%s: %s" % (endpoint, payload.get("msg") or "code " + code))
                time.sleep(1.5 * (attempt + 1))
                continue
            data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            kind = str(data.get("type") or "").lower()
            if kind and kind != "video":
                images = [u for u in (data.get("images") or []) if isinstance(u, str)]
                if images:
                    return {"kind": "images", "images": images,
                            "title": str(data.get("title") or data.get("desc") or ""),
                            "author": str(_object_field(data, "author").get("name") or ""),
                            "cover": data.get("cover") or "", "quality": "",
                            "route": "bugpk"}
                raise ChannelsError("unsupported media type: %s" % kind)
            media, label = _pick_backup(data.get("video_backup") or [], quality)
            if not media:
                media = data.get("url") if isinstance(data.get("url"), str) else None
            if not media:
                errors.append("%s: success but no video url" % endpoint)
                continue
            extra_info = data.get("extra") if isinstance(data.get("extra"), dict) else {}
            return {"kind": "video", "media_url": media,
                    "title": str(data.get("title") or data.get("desc") or ""),
                    "author": str(_object_field(data, "author").get("name") or ""),
                    "cover": data.get("cover") or "",
                    "quality": label or str(data.get("quality") or ""),
                    "expire": str(extra_info.get("expire_time") or ""),
                    "size": str(data.get("size_label") or ""),
                    "route": "bugpk"}
    raise ChannelsError("parse failed: " + " ; ".join(dict.fromkeys(errors) or ["no response"]))


# ---------------- 线路 B：元宝（需 Cookie） ----------------

def _resolve_yuanbao(link: str, cookie: str, extra_headers: dict, quality: str,
                    timeout: float) -> dict:
    headers = {
        "Origin": YUANBAO_ORIGIN,
        "Referer": YUANBAO_ORIGIN + "/",
        "Accept": "application/json",
        "x-source": "web",
        "Content-Type": "application/json;charset=utf-8",
    }
    for key in ("authorization", "t-userid", "x-id", "x-device-id", "x-hy92", "x-hy93"):
        if key in extra_headers:
            headers[key] = extra_headers[key]

    status, parsed = _json("POST", YUANBAO_PARSE, headers=headers,
                           payload={"type": "video_channel_url", "url": link, "scene": 1},
                           cookie=cookie, timeout=timeout)
    if status in (401, 403):
        raise ChannelsError("yuanbao rejected (HTTP %s), cookie expired" % status)
    if status != 200 or not parsed:
        raise ChannelsError("yuanbao parse api failed (HTTP %s)" % status)
    if parsed.get("code") != 0:
        raise ChannelsError("yuanbao parse failed (code=%s) %s"
                            % (parsed.get("code"), parsed.get("message") or ""))

    data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
    playable = data.get("playable_url")
    if not isinstance(playable, str):
        raise ChannelsError("yuanbao returned no preview url")

    split = urlsplit(playable)
    query = parse_qs(split.query)
    token = (query.get("token") or [""])[0]
    eid = (query.get("eid") or [""])[0]
    if split.netloc != "channels.weixin.qq.com" or not token or not eid:
        raise ChannelsError("yuanbao preview url missing token/eid")

    rid = "%x-%s" % (int(time.time()), os.urandom(4).hex())
    feed_url = FEED_INFO + "?" + urlencode({"_rid": rid, "_pageUrl": PREVIEW + "/pages/feed"})
    status, profile = _json("POST", feed_url,
                            headers={"Origin": "https://channels.weixin.qq.com",
                                     "Referer": playable, "Accept": "application/json",
                                     "Content-Type": "application/json;charset=utf-8"},
                            payload={"baseReq": {"generalToken": token}, "exportId": eid},
                            timeout=timeout)
    if status in (401, 403):
        raise ChannelsError("wechat channel rejected (HTTP %s), preview token expired" % status)
    if status != 200 or not profile:
        raise ChannelsError("wechat channel preview api failed (HTTP %s)" % status)

    body = profile.get("data") if isinstance(profile.get("data"), dict) else {}
    err = _object_field(body, "errMsg")
    if profile.get("errCode", 0) != 0 or any(err.get(k) for k in ("type", "title", "content")):
        raise ChannelsError("preview failed: " + (err.get("title") or err.get("content")
                                                  or "content unavailable"))

    feed = _object_field(body, "feedInfo")
    author = str(_object_field(body, "authorInfo").get("nickname") or data.get("author") or "")
    desc = str(feed.get("description") or data.get("desc") or "")

    if feed.get("mediaType") == 4:
        codec = "h265" if quality == "h265" else "h264"
        other = "h264" if codec == "h265" else "h265"
        media = (_object_field(feed, codec + "VideoInfo").get("videoUrl")
                 or feed.get("videoUrl")
                 or _object_field(feed, other + "VideoInfo").get("videoUrl"))
        if not isinstance(media, str) or not media.startswith("http"):
            raise ChannelsError("no downloadable video url in feed")
        return {"kind": "video", "media_url": media, "title": desc, "author": author,
                "cover": feed.get("coverUrl") or "", "quality": codec, "route": "yuanbao"}

    if feed.get("mediaType") == 2:
        pics = [p.get("url") for p in (feed.get("picInfo") or [])
                if isinstance(p, dict) and isinstance(p.get("url"), str)]
        if pics:
            return {"kind": "images", "images": pics, "title": desc, "author": author,
                    "cover": feed.get("coverUrl") or "", "quality": "", "route": "yuanbao"}

    raise ChannelsError("not a downloadable video (live replay or restricted content)")


def _resolve_media(link: str, quality: str, timeout: float, source: str) -> dict:
    if source == "yuanbao":
        auth = _find_auth()
        if not auth:
            raise ChannelsError("yuanbao source requires cookie")
        return _resolve_yuanbao(link, auth[0], auth[1], quality, timeout)
    if source == "bugpk":
        return _resolve_bugpk(link, quality, timeout)
    # auto：公开接口免登录、免凭据，先走它（省去读 Firefox Cookie 的启动开销）；
    # 只有它失败才值得花代价找元宝 Cookie。
    try:
        return _resolve_bugpk(link, quality, timeout)
    except ChannelsError as exc:
        auth = _find_auth()
        if not auth:
            raise
        print("  bugpk unavailable (%s), trying yuanbao" % exc)
        return _resolve_yuanbao(link, auth[0], auth[1], quality, timeout)


# ---------------- 命名 ----------------

def _safe_name(text: str, limit: int = 120) -> str:
    # bugpk 的 title 可能带真实换行/控制字符，Windows 文件名不允许，先清掉
    text = re.sub(r"[\x00-\x1f\x7f]+", "_", text or "")
    name = FileHandler.sanitize_filename(text or "video").strip(" .")
    return (name[:limit] or "video")


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(2, 1000):
        candidate = path.with_name("%s-%d%s" % (path.stem, index, path.suffix))
        if not candidate.exists():
            return candidate
    raise ChannelsError("too many same-name files: %s" % path.name)


def _base_name(item: dict) -> str:
    """有标题用标题；没有就用 作者-短ID，避免一堆同名文件。"""
    title = (item.get("title") or "").strip()
    if title:
        return _safe_name(title)
    author = (item.get("author") or "").strip()
    short_id = item.get("id") or ""
    if author and short_id:
        return _safe_name("%s-%s" % (author, short_id))
    return _safe_name(author or short_id or "video")


# ---------------- 入口 ----------------

def download(url: str, output_dir: str, filename: str = None, stop=None,
             progress_factory=None, quality: str = "best", source: str = "auto",
             timeout: float = 60) -> Result:
    """下载一个视频号链接。返回与 fetch 相同的 Result，方便上层统一报告。"""
    links = _extract_links([url])

    directory = Path(output_dir).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)

    from fetch.download import fetch

    saved = 0
    reasons: list[str] = []
    for link in links:
        if stop is not None and stop.is_set():
            return Result(False, "aborted", False)
        try:
            item = _resolve_media(link, quality, timeout, source)
        except ChannelsError as exc:
            reasons.append(str(exc))
            continue
        item["id"] = link.rsplit("/", 1)[-1]
        print("  route: %s  author: %s" % (item["route"], item["author"] or "unknown"))
        if item.get("quality") or item.get("size") or item.get("expire"):
            detail = "  ".join(x for x in (
                "quality %s" % item["quality"] if item.get("quality") else "",
                "size %s" % item["size"] if item.get("size") else "",
                "expire %s" % item["expire"] if item.get("expire") else "") if x)
            print("  %s" % detail)

        stem = filename or _base_name(item)
        if item["kind"] == "video":
            if not stem.lower().endswith(".mp4"):
                stem += ".mp4"
            target = _unique_path(directory / stem)
            bar = progress_factory() if progress_factory else None
            res = fetch(item["media_url"], str(directory), filename=target.name,
                        progress=bar, stop=stop)
            if bar is not None:
                bar.finish()
            if not res.ok:
                reasons.append("%s: %s" % (target.name, res.reason))
                continue
            saved += 1
        else:
            folder = _unique_path(directory / stem)
            folder.mkdir(parents=True, exist_ok=False)
            ok = True
            for index, img in enumerate(item["images"], 1):
                bar = progress_factory() if progress_factory else None
                res = fetch(img, str(folder), filename="%02d.jpg" % index,
                            progress=bar, stop=stop)
                if bar is not None:
                    bar.finish()
                if not res.ok:
                    reasons.append("%s: image %d %s" % (stem, index, res.reason))
                    ok = False
            saved += len(item["images"]) if ok else 0

    if saved and not reasons:
        return Result(True, "", False)
    if saved:
        return Result(True, "; ".join(reasons[:3]), False)
    return Result(False, "; ".join(reasons[:3]) or "no item resolved", False)
