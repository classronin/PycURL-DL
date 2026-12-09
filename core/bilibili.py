# core/bilibili.py - B 站视频下载（复用本项目已有的引擎与 Firefox cookie）
#
# 依据（E:\source\github.com\nilaoda\BBDown\BBDown-1.6.3，读源码得出，不凭记忆）：
#   BBDown.Core\Util\HTTPUtil.cs          请求带 Cookie；api.bilibili.com 需要
#                                         Referer: https://www.bilibili.com
#   BBDown.Core\Fetcher\NormalInfoFetcher.cs
#                                         https://api.bilibili.com/x/web-interface/view
#                                         -> data.title / aid / bvid / pages[].cid / pages[].part
#                                         分P就是 pages，一页一个 cid
#   BBDown\BBDownUtil.cs  RSubString/GetMixinKey/CheckLogin
#                                         https://api.bilibili.com/x/web-interface/nav
#                                         -> data.wbi_img.img_url / sub_url
#                                         取各自文件名（去目录、去扩展名）拼成 64 字符，
#                                         再按 mixinKeyEncTab 的 32 位索引重排 -> mixinKey
#   BBDown.Core\Parser.cs  WbiSign        w_rid = md5(query + mixinKey)，
#                                         query 是已用 & 拼好的参数串
#   BBDown.Core\Parser.cs  GetPlayJsonAsync
#                                         https://api.bilibili.com/x/player/wbi/playurl
#                                         ?avid=&cid=&fnval=4048&fnver=0&fourk=1
#                                          &otype=json&qn=127&wts=
#                                         fnval=4048 才返回 DASH（音视频分离）
#   BBDown.Core\Parser.cs  BaseUrlRegex   "http.*:\d+"：带端口的 PCDN 地址要跳过，
#                                         优先选不带端口的 CDN
#   BBDown.Core\Config.cs  qualitys       127=8K 126=杜比 125=HDR 120=4K 116=1080P60
#                                         112=1080P+ 80=1080P 74=720P60 64=720P
#                                         32=480P 16=360P
#   BBDown\BBDownDownloadUtil.cs          下载带 Referer + User-Agent: Mozilla/5.0
#   BBDown\BBDownMuxer.cs                 DASH 音视频分离，用 ffmpeg "-c copy" 合并
#
# 本模块只做“取流地址 + 选流 + 合并”，真正的字节传输全部交给 core/download.py 的 fetch，
# 所以分段下载、心跳判死、续传、sha256 账本与其它下载完全同一条路径。
import json
import os
import re
import shutil
import subprocess
import time
from hashlib import md5
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import pycurl

import config
from core import curl_session
from core.download import Result
from utils import firefox_cookies
from utils.file_handler import FileHandler

API_REFERER = 'https://www.bilibili.com/'
# BBDown GetMixinKey 的重排表，逐字节照抄，不要改
_MIXIN_KEY_TAB = (46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
                  27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13)

# 画质 id -> 名称（Config.cs qualitys）
QUALITY = {127: '8K', 126: 'Dolby', 125: 'HDR', 120: '4K', 116: '1080P60',
           112: '1080P+', 80: '1080P', 74: '720P60', 64: '720P', 48: '720P',
           32: '480P', 16: '360P', 6: '240P', 5: '144P'}

_BV = re.compile(r'(BV[0-9A-Za-z]{10})')
_AV = re.compile(r'/video/av(\d+)', re.I)
_EP = re.compile(r'/bangumi/play/ep(\d+)', re.I)
_SS = re.compile(r'/bangumi/play/ss(\d+)', re.I)
_PORT_URL = re.compile(r'http.*:\d+')
_ID_IN_URL = re.compile(r'[?&](?:bvid|aid|ep_id|season_id)=([^&#]+)', re.I)

_wbi_key = None
_cookie_ready = False


# ---------------- 站点上下文 ----------------

def is_bilibili(url: str) -> bool:
    probe = url if '://' in url else 'https://' + url
    host = (urlparse(probe).hostname or '').lower()
    return host.endswith('bilibili.com') or host.endswith('b23.tv') or host.endswith('bilibili.tv')


def _ensure_context():
    """注册 Referer 与 Firefox 里现成的 B 站 Cookie（只做一次）"""
    global _cookie_ready
    if _cookie_ready:
        return
    _cookie_ready = True
    for suffix in ('bilibili.com', 'bilivideo.com', 'bilivideo.cn', 'hdslb.com',
                   'akamaized.net', 'biliapi.net'):
        curl_session.set_site_headers(suffix, {'Referer': API_REFERER})
    if not getattr(config, 'ENABLE_COOKIE', False):
        return
    try:
        cookies, profile = firefox_cookies.cookies_for_host('bilibili.com')
    except Exception:
        return
    if not cookies:
        return
    # HttpOnly 的 SESSDATA 也在 cookies.sqlite 的明文列里，直接带上
    curl_session.set_site_cookies('bilibili.com', '; '.join('%s=%s' % kv for kv in cookies.items()))
    if profile:
        ua = firefox_cookies.user_agent(profile)
        if ua:
            # 与浏览器同一 UA，减少 -352 风控概率
            curl_session.set_site_headers('bilibili.com', {'Referer': API_REFERER,
                                                           'User-Agent': ua})


def _get_json(url: str):
    """取 JSON；返回 (dict 或 None, 原始文本)"""
    curl = curl_session.new_curl()
    buf = []
    try:
        curl.setopt(pycurl.URL, url)
        curl.setopt(pycurl.NOPROGRESS, 1)     # API 请求不要内置进度条
        curl.setopt(pycurl.WRITEFUNCTION, lambda d: (buf.append(d), len(d))[1])
        curl_session.prepare(curl, url)
        curl.perform()
        text = b''.join(buf).decode('utf-8', 'ignore')
        try:
            return json.loads(text), text
        except ValueError:
            return None, text
    except pycurl.error as exc:
        return None, str(exc)
    finally:
        curl.close()


# ---------------- WBI 签名 ----------------

def _rsub(url: str) -> str:
    """BBDown RSubString：取最后一个 / 之后、最后一个 . 之前的文件名"""
    name = url[url.rfind('/') + 1:]
    return name[:name.rfind('.')] if '.' in name else name


def _mixin_key(orig: str) -> str:
    return ''.join(orig[i] for i in _MIXIN_KEY_TAB if i < len(orig))


def _wbi() -> str:
    """nav 接口取 img_key + sub_key 拼 mixinKey，缓存一次"""
    global _wbi_key
    if _wbi_key:
        return _wbi_key
    data, _ = _get_json('https://api.bilibili.com/x/web-interface/nav')
    try:
        img = data['data']['wbi_img']
        _wbi_key = _mixin_key(_rsub(img['img_url']) + _rsub(img['sub_url']))
    except (KeyError, TypeError):
        _wbi_key = ''
    return _wbi_key


def _sign(query: str) -> str:
    """WbiSign：w_rid = md5(query + mixinKey)"""
    key = _wbi()
    if not key:
        return query
    return '%s&w_rid=%s' % (query, md5((query + key).encode()).hexdigest())


# ---------------- 取视频信息 ----------------

# 页面分享链接里一堆跳转追踪参数，只留 p（分P）
_DROP_PARAMS = ('trackid', 'spm_id_from', 'vd_source', 'from', 'from_source', 'bbid',
                'session_id', 'is_story_h5', 'share_source', 'share_medium', 'share_plat',
                'share_tag', 'unique_k', 'timestamp', 'up_id', 'broadcast_type', 'csource')


def display_url(url: str) -> str:
    """日志里只显示干净的地址，不打印别人的追踪 id"""
    probe = url if '://' in url else 'https://' + url
    parts = urlparse(probe)
    if not parts.hostname:
        return url
    query = parse_qs(parts.query)
    kept = [(k, v) for k, v in query.items() if k not in _DROP_PARAMS]
    tail = '?' + urlencode([(k, vv) for k, vs in kept for vv in vs]) if kept else ''
    return '%s://%s%s%s' % (parts.scheme, parts.netloc, parts.path, tail)


def _parse_target(url: str):
    """从网页链接里认出 (类型, 标识, 分P号)"""
    match = _BV.search(url)
    if match:
        return 'bvid', match.group(1), _page_of(url)
    match = _AV.search(url)
    if match:
        return 'aid', match.group(1), _page_of(url)
    match = _EP.search(url)
    if match:
        return 'ep', match.group(1), None
    match = _SS.search(url)
    if match:
        return 'ss', match.group(1), None
    query = _ID_IN_URL.search(url)
    if query:
        key, value = query.group(1).lower(), query.group(2)
        if key == 'bvid':
            return 'bvid', value, _page_of(url)
        if key == 'aid':
            return 'aid', value, _page_of(url)
        if key == 'ep_id':
            return 'ep', value, None
        if key == 'season_id':
            return 'ss', value, None
    return None, None, None


def _page_of(url: str):
    """?p=3 → 3（分P 序号；没有就 None）"""
    values = parse_qs(urlparse(url if '://' in url else 'https://' + url).query).get('p')
    if not values:
        return None
    try:
        page = int(values[0])
    except (TypeError, ValueError):
        return None
    return page if page > 0 else None


def _short_link(url: str) -> str:
    """b23.tv 短链：跟随跳转拿到真实地址"""
    curl = curl_session.new_curl()
    try:
        curl.setopt(pycurl.URL, url)
        curl.setopt(pycurl.NOPROGRESS, 1)
        curl.setopt(pycurl.WRITEFUNCTION, lambda d: len(d))
        curl.setopt(pycurl.FOLLOWLOCATION, 1)
        curl_session.prepare(curl, url)
        curl.perform()
        return curl.getinfo(pycurl.EFFECTIVE_URL) or url
    except pycurl.error:
        return url
    finally:
        curl.close()


def _video_info(kind: str, ident: str):
    """普通视频：view 接口拿 title/aid/pages；番剧：pgc season 接口拿 episodes"""
    if kind in ('bvid', 'aid'):
        param = 'bvid=%s' % ident if kind == 'bvid' else 'aid=%s' % ident
        data, text = _get_json('https://api.bilibili.com/x/web-interface/view?' + param)
        if not data or data.get('code') != 0:
            code = (data or {}).get('code')
            return None, 'view api failed (code %s)' % code
        info = data['data']
        pages = [{'cid': p['cid'], 'part': (p.get('part') or '').strip(),
                  'page': p.get('page', i + 1)} for i, p in enumerate(info.get('pages') or [])]
        return {'title': (info.get('title') or '').strip(), 'aid': info.get('aid'),
                'bvid': info.get('bvid'), 'pages': pages, 'bangumi': False}, ''

    # 番剧：ep_id 直接要，ss_id 取第一集
    if kind == 'ep':
        data, _ = _get_json('https://api.bilibili.com/pgc/view/web/season?ep_id=%s' % ident)
        want_ep = ident
    else:
        data, _ = _get_json('https://api.bilibili.com/pgc/view/web/season?season_id=%s' % ident)
        want_ep = None
    if not data or data.get('code') != 0:
        return None, 'pgc api failed (code %s)' % (data or {}).get('code')
    result = data['result']
    episodes = result.get('episodes') or []
    if not episodes:
        return None, 'no episode found'
    picked = [e for e in episodes if str(e.get('id')) == str(want_ep)] or episodes[:1]
    pages = [{'cid': e['cid'], 'part': (e.get('title') or e.get('long_title') or '').strip(),
              'page': i + 1} for i, e in enumerate(picked)]
    return {'title': (result.get('season_title') or result.get('title') or '').strip(),
            'aid': picked[0].get('aid'), 'bvid': picked[0].get('bvid'),
            'pages': pages, 'bangumi': True, 'ep_id': picked[0].get('id')}, ''


def _pick_url(node: dict) -> str:
    """baseUrl 优先，backup_url 兜底；跳过带端口的 PCDN（BBDown BaseUrlRegex）"""
    urls = [node.get('baseUrl') or node.get('base_url') or '']
    urls += list(node.get('backupUrl') or node.get('backup_url') or [])
    urls = [u for u in urls if u]
    for url in urls:
        if not _PORT_URL.search(url):
            return url
    return urls[0] if urls else ''


def _playurl(aid, cid, bangumi: bool, ep_id=None):
    """取 DASH 流。返回 (video 列表, audio 列表, 说明)"""
    ts = int(time.time())
    if bangumi:
        query = ('avid=%s&cid=%s&fnval=4048&fnver=0&fourk=1&module=bangumi'
                 '&otype=json&qn=127&ep_id=%s&session=&wts=%s' % (aid, cid, ep_id, ts))
        url = 'https://api.bilibili.com/pgc/player/web/playurl?' + query
    else:
        query = ('avid=%s&cid=%s&fnval=4048&fnver=0&fourk=1&otype=json&qn=127&wts=%s'
                 % (aid, cid, ts))
        url = 'https://api.bilibili.com/x/player/wbi/playurl?' + _sign(query)

    data, text = _get_json(url)
    if not data:
        return None, None, 'playurl returned non-JSON'
    code = data.get('code')
    if code != 0:
        message = data.get('message') or data.get('msg') or ''
        return None, None, 'playurl code %s %s' % (code, message)
    body = data.get('data') or data.get('result') or {}
    dash = body.get('dash')
    if not dash:
        return None, None, 'no DASH (need login or video is not DASH)'
    return dash.get('video') or [], dash.get('audio') or [], ''


def _best_streams(videos, audios):
    """按画质 id 取最高；音频取带宽最大（BBDown 的 dfn/bandwith 排序同理）"""
    if not videos:
        return None, None, ''
    video = max(videos, key=lambda v: (int(v.get('id') or 0), int(v.get('bandwidth') or 0)))
    quality_id = int(video.get('id') or 0)
    # 同画质下 AV1(13)/HEVC(12)/AVC(7)：HEVC/AVC 兼容性最好，AV1 体积最小。
    # 默认取同 id 里码率最高的那条，保持“不猜”的确定性。
    audio = None
    if audios:
        # 只挑常规音轨，排除杜比/无损（30250/30251，多数播放器不支持且需要大会员）
        normal = [a for a in audios if int(a.get('id') or 0) < 30250] or audios
        audio = max(normal, key=lambda a: int(a.get('bandwidth') or 0))
    return video, audio, QUALITY.get(quality_id, str(quality_id))


def _safe_name(text: str, limit: int = 120) -> str:
    name = FileHandler.sanitize_filename(text or 'video').strip(' .')
    return (name[:limit] or 'video')


def _mux(video_path: Path, audio_path: Path, out_path: Path) -> bool:
    """ffmpeg -c copy 合并 DASH 音视频（BBDownMuxer 同参数）"""
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        return False
    args = [ffmpeg, '-y', '-loglevel', 'error', '-i', str(video_path)]
    if audio_path is not None:
        args += ['-i', str(audio_path), '-map', '0:v:0', '-map', '1:a:0']
    args += ['-c', 'copy', str(out_path)]
    try:
        done = subprocess.run(args, capture_output=True)
    except OSError:
        return False
    return done.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0


def download(url: str, output_dir: str, filename: str = None, stop=None,
             progress_factory=None) -> Result:
    """下载一个 B 站视频。返回与 fetch 相同的 Result，方便上层统一报告"""
    _ensure_context()

    if '://' not in url:
        url = 'https://' + url
    if 'b23.tv' in (urlparse(url).hostname or ''):
        url = _short_link(url)

    kind, ident, page_no = _parse_target(url)
    if not kind:
        return Result(False, 'cannot recognize bilibili id in url', False)

    info, reason = _video_info(kind, ident)
    if not info:
        return Result(False, reason, False)

    title = _safe_name(filename or info['title'])
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    all_pages = info['pages']
    # 链接带 ?p=3 就只下这一P，否则全下
    if page_no:
        pages = [p for p in all_pages if p.get('page') == page_no]
        if not pages:
            return Result(False, 'page %d not found' % page_no, False)
    else:
        pages = all_pages
    if not pages:
        return Result(False, 'no page found', False)

    from core.download import fetch

    total = len(all_pages)
    failed = 0
    reasons = []
    for page in pages:
        if stop is not None and stop.is_set():
            return Result(False, 'aborted', False)

        videos, audios, why = _playurl(info['aid'], page['cid'], info['bangumi'],
                                       info.get('ep_id'))
        if not videos:
            failed += 1
            reasons.append(why or 'no video stream')
            continue

        video_node, audio_node, label = _best_streams(videos, audios)
        if not video_node:
            failed += 1
            reasons.append('no video stream')
            continue

        # 多P/多集时文件名带序号与分P名，单P直接用标题
        if total > 1:
            stem = '%s_p%02d_%s' % (title, page['page'], _safe_name(page['part'], 60))
        else:
            stem = title
        final = out_dir / (stem + '.mp4')
        if final.exists() and final.stat().st_size > 0:
            continue

        work = out_dir / ('%s.pcdl' % stem)
        work.mkdir(parents=True, exist_ok=True)
        v_file = work / 'video.m4s'
        a_file = work / 'audio.m4s'

        bar = progress_factory() if progress_factory else None
        v_res = fetch(_pick_url(video_node), str(work), filename='video.m4s',
                      progress=bar, stop=stop)
        if bar is not None:
            bar.finish()
        if not v_res.ok:
            failed += 1
            reasons.append('%s: video %s' % (stem, v_res.reason))
            shutil.rmtree(work, ignore_errors=True)
            continue

        a_ok = True
        if audio_node:
            bar = progress_factory() if progress_factory else None
            a_res = fetch(_pick_url(audio_node), str(work), filename='audio.m4s',
                          progress=bar, stop=stop)
            if bar is not None:
                bar.finish()
            a_ok = a_res.ok
            if not a_ok:
                reasons.append('%s: audio %s' % (stem, a_res.reason))

        if a_ok and _mux(v_file, a_file if audio_node else None, final):
            print('  %s  %s' % (label or 'video', final.name), flush=True)
            shutil.rmtree(work, ignore_errors=True)
            continue

        # 合并失败：保留视频单轨，至少可用
        if v_file.exists():
            fallback = out_dir / (stem + '.video-only.mp4')
            try:
                os.replace(v_file, fallback)
            except OSError:
                pass
        shutil.rmtree(work, ignore_errors=True)
        failed += 1
        reasons.append('%s: mux failed' % stem)

    if total and failed == 0:
        return Result(True, '', False)
    if failed < total:
        return Result(True, '; '.join(reasons[:3]), False)
    return Result(False, '; '.join(reasons[:3]) or 'all pages failed', False)
