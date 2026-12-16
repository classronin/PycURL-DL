# transport/probe.py - 远端长度/候选地址探测（只依赖 curl_session）
import pycurl

from transport import curl_session
from utils.url_utils import to_ascii


def total_from_headers(headers: dict, status: int, offset: int = 0) -> int:
    """206/416 的 Content-Range 里是总量；200 的 Content-Length 就是总量"""
    content_range = headers.get('content-range', '')
    if '/' in content_range:
        tail = content_range.rsplit('/', 1)[-1].strip()
        if tail.isdigit():
            return int(tail)
    length = headers.get('content-length', '')
    if length.isdigit():
        total = int(length)
        # 206 的 Content-Length 是本段长度，要加上起点；416 的 Content-Length 不可信
        if status == 206:
            return offset + total if offset else total
        return total
    return 0


def remote_probe_info(url: str, start: int = 0, timeout: float = None):
    """1 字节 Range 探远端：返回 (状态码, 总字节, 跳转后地址, 响应头)

    响应头一起带回来：分段引擎没有逐块写回调，要靠 Content-Disposition /
    Content-Type 给最终文件定名（例如 /download 返回 video/mp4 + 真名）。
    """
    curl = curl_session.new_curl()
    headers = {}

    def on_header(line):
        text = line.decode('iso-8859-1', errors='ignore').strip()
        if text[:5] == 'HTTP/':
            parts = text.split()
            headers.clear()                   # 只看最后一段响应头
            if len(parts) >= 2 and parts[1].isdigit():
                headers[':status'] = parts[1]
        elif ':' in text:
            key, value = text.split(':', 1)
            headers[key.strip().lower()] = value.strip()
        return len(line)

    def on_body(data):
        # 头到手就能判了，正文不必收：服务器可以不理会 `Range: 0-0` 回 200 + 整个文件。
        # 写回调返回的字节数与收到的不符，libcurl 就地掐断；3xx 那一跳的正文让它读完。
        if 300 <= int(headers.get(':status') or 0) < 400:
            return len(data)
        return 0

    final_url = url
    try:
        curl.setopt(pycurl.URL, to_ascii(url))
        curl.setopt(pycurl.RANGE, '%d-%d' % (start, start))
        curl.setopt(pycurl.NOPROGRESS, 1)
        if timeout is not None:
            curl.setopt(pycurl.TIMEOUT, max(1, int(round(timeout))))
        curl.setopt(pycurl.WRITEFUNCTION, on_body)
        curl_session.prepare(curl, url, on_header=on_header)
        try:
            curl.perform()
        except pycurl.error:
            pass
        status = curl.getinfo(pycurl.RESPONSE_CODE)
        total = total_from_headers(headers, status, start)
        final_url = curl.getinfo(pycurl.EFFECTIVE_URL) or url
        if status in (200, 206, 416):
            return status, total, final_url, dict(headers)
        return status, -1, final_url, dict(headers)
    except Exception:
        return -1, -1, final_url, {}
    finally:
        curl.close()


def remote_probe(url: str, start: int = 0, timeout: float = None):
    """1 字节 Range 探远端总长度：(状态码, 总字节, 跳转后的真实地址)"""
    status, total, final_url, _headers = remote_probe_info(url, start, timeout)
    return status, total, final_url


def probe_candidates(candidates, timeout: float = 5.0):
    """并发探测多个候选地址，保持输入优先级（Surge ProbeMirrorsWithProxy）。

    返回 [(原始候选, 状态码, 总长, 跳转后的真实地址, 响应头), ...]，顺序与输入一致。
    """
    urls = list(dict.fromkeys(u for u in (candidates or []) if u))
    if not urls:
        return []

    def one(u):
        try:
            status, total, eff, headers = remote_probe_info(u, 0, timeout=timeout)
        except Exception:
            status, total, eff, headers = -1, -1, u, {}
        return (u, status, total, eff or u, headers)

    if len(urls) == 1:
        return [one(urls[0])]

    from concurrent.futures import ThreadPoolExecutor
    out = [None] * len(urls)
    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
        futures = [pool.submit(one, u) for u in urls]
        for i, fut in enumerate(futures):
            try:
                out[i] = fut.result()
            except Exception:
                out[i] = (urls[i], -1, -1, urls[i], {})
    return out


def remote_size(url: str, start: int = 0):
    status, total, _ = remote_probe(url, start)
    return status, total