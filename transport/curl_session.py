# curl_session.py - PyCURL 句柄工厂
# 统一 HTTP/2、压缩、代理、超时、低速判定、Cookie、自定义请求头；批量模式按线程复用句柄
import threading
import time
from urllib.parse import urlparse

import certifi
import pycurl

import config
from utils.cookie_manager import CookieManager
from utils.http_headers import HeaderManager

_local = threading.local()
_cookie_manager = None
_cookie_init_lock = threading.Lock()

_PROXY_TYPE_MAP = {
    'http': pycurl.PROXYTYPE_HTTP,
    'socks4': pycurl.PROXYTYPE_SOCKS4,
    'socks5': pycurl.PROXYTYPE_SOCKS5,
}
# 这个 pycurl 构建没有暴露 PROXYTYPE_HTTPS，留空让 curl 按代理 URL 的 scheme 判断
if hasattr(pycurl, 'PROXYTYPE_HTTPS'):
    _PROXY_TYPE_MAP['https'] = pycurl.PROXYTYPE_HTTPS

# 这些头由 libcurl 自己管理，手工再写会打架（尤其 Connection 会破坏连接复用）
_SKIP_HEADERS = {'connection', 'accept-encoding', 'host', 'content-length', 'user-agent'}


def _noop_progress(dltotal, dlnow, ultotal, ulnow):
    """占位进度回调：只为占掉 libcurl 内置进度表的位置（见 configure 里的说明）"""
    return 0


def configure(curl: pycurl.Curl, with_progress: bool = False,
              connect_timeout: float = None, compress: bool = True) -> pycurl.Curl:
    """给句柄套上统一配置：唯一一处设置连接级选项的地方

    connect_timeout: 只给批量轴用（config.CONNECT_TIMEOUT_BATCH）。
    依据 docs/libcurl/opts/CURLOPT_CONNECTTIMEOUT.md：连接阶段 "includes the name resolve
    (DNS) and all protocol handshakes and negotiations until there is an established connection"
    —— 它就是为连接阶段设的预算，stall_guard 管不到这一段（那条只认 dlnow 停涨）。
    不给就用单文件轴的 config.CONNECT_TIMEOUT。

    compress: 分段轴传 False。Surge 的 newConcurrentClient 设 `DisableCompression: true`
    （internal/engine/concurrent/downloader.go:221，注释 "Files are usually already compressed"），
    即 Range 请求根本不发 Accept-Encoding。curl 侧对应的是**不设** CURLOPT_ACCEPT_ENCODING：
    一设，libcurl 就自己解压，字节数/偏移按解压后的流算，与 Range 的字节范围对不上。
    """
    curl.setopt(pycurl.USERAGENT, config.USER_AGENT)
    curl.setopt(pycurl.FOLLOWLOCATION, 1)
    curl.setopt(pycurl.MAXREDIRS, 5)
    curl.setopt(pycurl.CONNECTTIMEOUT, connect_timeout or config.CONNECT_TIMEOUT)
    curl.setopt(pycurl.TIMEOUT, config.TIMEOUT)
    curl.setopt(pycurl.CAINFO, certifi.where())
    curl.setopt(pycurl.VERBOSE, 0)
    curl.setopt(pycurl.NOSIGNAL, 1)
    curl.setopt(pycurl.TCP_KEEPALIVE, 1)
    # 进度回调：NOPROGRESS=0 时 libcurl 会画它自带的进度表（stderr 上那三行 % Total ...）；
    # 而 CURLOPT_NOPROGRESS.md 写明 NOPROGRESS=1 会连带让 XFERINFOFUNCTION 不再被调用，
    # 停滞判死（stall_guard）就废了。按 CURLOPT_XFERINFOFUNCTION.md：
    # "This function gets called by libcurl instead of its internal equivalent"，NULL 才用内部进度表。
    # 所以这里默认挂一个空回调，谁要自己的进度谁再覆盖。
    curl.setopt(pycurl.NOPROGRESS, 0)
    curl.setopt(pycurl.XFERINFOFUNCTION, _noop_progress)

    if getattr(config, 'ENABLE_DNS_CACHE', True):
        curl.setopt(pycurl.DNS_CACHE_TIMEOUT, getattr(config, 'DNS_CACHE_TTL', 300))

    # 名字解析走哪条路：与火狐一致，用 DoH（config.DOH_URL 的注释里是 prefs.js 的两行原文）。
    # 依据 docs/libcurl/opts/CURLOPT_DOH_URL.md：给这个 URL，libcurl 就把名字 POST 过去解析。
    if getattr(config, 'DOH_URL', ''):
        try:
            curl.setopt(pycurl.DOH_URL, config.DOH_URL)
        except (AttributeError, pycurl.error):
            pass

    if getattr(config, 'MAX_CONNECTS', 0) > 0:
        curl.setopt(pycurl.MAXCONNECTS, config.MAX_CONNECTS)

    # 接收缓冲：libcurl 默认 16KB（CURL_MAX_WRITE_SIZE），写回调会切得很碎；
    # 调大减少写回调次数与随机写的 lseek 系统调用（Surge 的 worker buffer 默认 512KB）。
    if getattr(config, 'BUFFERSIZE', 0) > 0:
        curl.setopt(pycurl.BUFFERSIZE, config.BUFFERSIZE)

    # HTTP/2（TLS 上协商，不支持时自动回落 HTTP/1.1）
    if getattr(config, 'ENABLE_HTTP2', True):
        try:
            curl.setopt(pycurl.HTTP_VERSION, pycurl.CURL_HTTP_VERSION_2TLS)
        except (AttributeError, pycurl.error):
            pass

    # 压缩：由 libcurl 解压，Python 侧拿到的是明文。
    # 分段轴（compress=False）不设这一项：Range 是按字节要的，服务端一压缩，偏移就全错。
    if compress and getattr(config, 'ENABLE_COMPRESSION', True):
        try:
            curl.setopt(pycurl.ENCODING, getattr(config, 'ACCEPT_ENCODING', 'gzip, deflate, br'))
        except pycurl.error:
            pass

    # 停滞判死：dlnow 停止增长超过 config.STALL_TIMEOUT 秒，由 XFERINFOFUNCTION 返回 1 即时中止
    # （见 config.py 的 STALL_TIMEOUT 注释与 docs/libcurl/opts/CURLOPT_XFERINFOFUNCTION.md）

    if getattr(config, 'LIMIT_RATE', 0) > 0:
        curl.setopt(pycurl.MAX_RECV_SPEED_LARGE, config.LIMIT_RATE)

    if getattr(config, 'PROXY', ''):
        curl.setopt(pycurl.PROXY, config.PROXY)
        if getattr(config, 'PROXY_AUTH', ''):
            curl.setopt(pycurl.PROXYUSERPWD, config.PROXY_AUTH)
        proxy_type = getattr(config, 'PROXY_TYPE', '').lower()
        if proxy_type in _PROXY_TYPE_MAP:
            curl.setopt(pycurl.PROXYTYPE, _PROXY_TYPE_MAP[proxy_type])

    return curl


def new_curl(with_progress: bool = False, compress: bool = True) -> pycurl.Curl:
    """一次性句柄：用完由调用方 close()"""
    return configure(pycurl.Curl(), with_progress=with_progress, compress=compress)


def stall_guard(timeout: float, from_start: bool = False):
    """返回一个 XFERINFOFUNCTION：dlnow 停止增长超过 timeout 秒就返回 1，让 libcurl 即时中止。

    依据 docs/libcurl/opts/CURLOPT_XFERINFOFUNCTION.md：
      - dlnow = "the number of bytes downloaded so far"：有下载就涨，无下载就停
      - "Return 1 from this callback to make libcurl abort the transfer"
      - 回调在无数据传输时约每秒一次，所以 timeout 秒内必然再来回调确认

    from_start=False（默认，单文件轴）：首次收到字节（dlnow>0）之后才开始计时，握手/连接阶段不算停滞。
    from_start=True（批量轴）：从**发出去那一刻**就开始计时 —— 批量里每个文件都小，
    一个文件只值这几秒；速率是死的、且超过 timeout，直接判死让位给下一个。
    """
    if from_start:
        state = {'last': 0, 'active': time.monotonic()}
    else:
        state = {'last': 0, 'active': None}

    def cb(dltotal, dlnow, ultotal, ulnow):
        now = time.monotonic()
        if dlnow > state['last']:
            state['last'] = dlnow
            state['active'] = now
        elif state['active'] is not None and now - state['active'] > timeout:
            return 1
        return 0

    return cb


def thread_curl() -> pycurl.Curl:
    """当前线程的常驻句柄：复用连接池，只改 URL / WRITEDATA"""
    curl = getattr(_local, 'curl', None)
    if curl is None:
        curl = new_curl()
        _local.curl = curl
    return curl


def reset_thread_curl() -> pycurl.Curl:
    """传输出错后重置选项（连接池保留），返回同一个句柄"""
    curl = thread_curl()
    curl.reset()
    return configure(curl)


def reuse_curl(with_progress: bool = False) -> pycurl.Curl:
    """取线程句柄并重置选项：连接、TLS 会话、DNS 缓存全部保留，换 URL 不再重新握手"""
    curl = getattr(_local, 'curl', None)
    if curl is None:
        curl = new_curl(with_progress=with_progress)
        _local.curl = curl
        return curl
    try:
        curl.reset()
    except Exception:
        pass
    return configure(curl, with_progress=with_progress)


def close_thread_curl() -> None:
    curl = getattr(_local, 'curl', None)
    if curl is not None:
        try:
            curl.close()
        except Exception:
            pass
        _local.curl = None


# ---------------- Cookie ----------------

def cookie_manager():
    """懒加载 Cookie 管理器；ENABLE_COOKIE=False 时返回 None"""
    global _cookie_manager
    if not getattr(config, 'ENABLE_COOKIE', False):
        return None
    if _cookie_manager is None:
        with _cookie_init_lock:
            if _cookie_manager is None:
                mgr = CookieManager(auto_backup=getattr(config, 'COOKIE_AUTO_BACKUP', True))
                if getattr(config, 'COOKIE_EXPIRE_CHECK', True):
                    try:
                        mgr.clear_expired_cookies()
                    except Exception:
                        pass
                _cookie_manager = mgr
    return _cookie_manager


def _domain_chain(host: str):
    """example.a.b -> example.a.b, a.b, b（从具体到宽泛）"""
    parts = host.split('.')
    for i in range(len(parts) - 1):
        yield '.'.join(parts[i:])


def _cookie_header(url: str):
    mgr = cookie_manager()
    if mgr is None:
        return None
    host = (urlparse(url).hostname or '').lower()
    if not host:
        return None
    pairs, seen = [], set()
    for domain in _domain_chain(host):
        for cookie in mgr.get_cookies_for_domain(domain):
            if cookie['name'] in seen:
                continue
            seen.add(cookie['name'])
            pairs.append("%s=%s" % (cookie['name'], cookie['value']))
    return '; '.join(pairs) if pairs else None


def _make_header_cb(url: str):
    """把响应里的 Set-Cookie 存回数据库"""
    mgr = cookie_manager()
    host = (urlparse(url).hostname or '').lower()

    def cb(line):
        try:
            text = line.decode('iso-8859-1', errors='ignore')
            if text.lower().startswith('set-cookie:'):
                raw = text.split(':', 1)[1].strip()
                parts = [p.strip() for p in raw.split(';')]
                if parts and '=' in parts[0]:
                    name, value = parts[0].split('=', 1)
                    path, expires, secure, httponly = '/', 0, False, False
                    for attr in parts[1:]:
                        key, _, val = attr.partition('=')
                        key = key.strip().lower()
                        if key == 'path':
                            path = val or '/'
                        elif key == 'max-age':
                            try:
                                expires = int(time.time()) + int(val)
                            except ValueError:
                                pass
                        elif key == 'secure':
                            secure = True
                        elif key == 'httponly':
                            httponly = True
                    mgr.add_cookie(host, name.strip(), value, path, expires, secure, httponly)
        except Exception:
            pass
        return len(line)

    return cb


# ---------------- 自定义请求头 / DNS ----------------

def _header_manager() -> HeaderManager:
    manager = getattr(_local, 'headers', None)
    if manager is None:
        manager = HeaderManager(user_agent=config.USER_AGENT)
        _local.headers = manager
    return manager


def _apply_headers(curl: pycurl.Curl, url: str) -> None:
    if not getattr(config, 'ENABLE_CUSTOM_HEADERS', True):
        return
    headers = dict(_header_manager().get_headers(url))
    headers.update(_site_for(url)[0])      # 站点级请求头（如 B 站 API 的 Referer/Origin）压过全局
    lines = ["%s: %s" % (k, v) for k, v in headers.items() if k.lower() not in _SKIP_HEADERS]
    curl.setopt(pycurl.HTTPHEADER, lines)


# ---------------- 站点级请求头 / Cookie（适配层用：B 站等） ----------------

_site_lock = threading.Lock()
_site_headers = {}
_site_cookies = {}


def set_site_headers(host: str, headers: dict) -> None:
    """给某个域名登记固定请求头，后续同域请求自动带上"""
    key = (host or '').lower().lstrip('.')
    if not key:
        return
    with _site_lock:
        _site_headers.setdefault(key, {}).update(headers or {})


def set_site_cookies(host: str, cookie: str) -> None:
    """给某个域名登记 Cookie 串（B 站这类 API 需要 SESSDATA 才给高清）"""
    key = (host or '').lower().lstrip('.')
    if not key:
        return
    with _site_lock:
        _site_cookies[key] = cookie or ''


def _site_for(url: str):
    """返回该 URL 命中的站点请求头与 Cookie（域名从具体到宽泛，取最具体的一条）"""
    host = (urlparse(url).hostname or '').lower()
    if not host:
        return {}, ''
    with _site_lock:
        for domain in _domain_chain(host):
            if domain in _site_headers or domain in _site_cookies:
                return dict(_site_headers.get(domain, {})), _site_cookies.get(domain, '')
    return {}, ''


def _apply_resolve(curl: pycurl.Curl, url: str) -> None:
    custom = getattr(config, 'CUSTOM_DNS', {}) or {}
    host = (urlparse(url).hostname or '').lower()
    ip = custom.get(host) or custom.get(urlparse(url).hostname or '')
    if not ip:
        return
    curl.setopt(pycurl.RESOLVE, ["%s:443:%s" % (host, ip), "%s:80:%s" % (host, ip)])


# ---------------- Cloudflare 通行证 ----------------

_cf_lock = threading.Lock()
_cf_context = {}


def set_cf_clearance(host: str, cookies: dict, ua: str = None) -> None:
    """登记某个域名的通行 cookie 与配套 UA，后续同域请求自动带上"""
    with _cf_lock:
        _cf_context[(host or '').lower().lstrip('.')] = {
            'cookies': dict(cookies or {}),
            'ua': ua,
        }


def _cf_for(url: str):
    host = (urlparse(url).hostname or '').lower()
    if not host:
        return None
    with _cf_lock:
        for domain, state in _cf_context.items():
            if host == domain or host.endswith('.' + domain):
                return state
    return None


def client_state(url: str, site_only: bool = False):
    """这个 URL 该带的请求头 / Cookie / UA：供别的引擎复用同一套口径

    口径和 prepare() 完全一样（全局头 + 站点覆盖头 + 站点 Cookie + 库 Cookie +
    cf_clearance 与其配套 UA），只是不往 pycurl 句柄里塞。
    site_only=True 时只给站点覆盖头，全局头交给对方（指纹自带的那套更像真浏览器）。
    返回 (headers dict, cookie 串, UA 或 None)
    """
    headers = {} if site_only else dict(_header_manager().get_headers(url))
    site_headers, site_cookie = _site_for(url)
    headers.update(site_headers)

    cookies = _cookie_header(url)
    if site_cookie:
        cookies = (site_cookie + '; ' + cookies) if cookies else site_cookie

    ua = None
    state = _cf_for(url)
    if state:
        extra = '; '.join('%s=%s' % (k, v) for k, v in state['cookies'].items())
        cookies = (cookies + '; ' + extra) if cookies else extra
        ua = state.get('ua')
    return headers, cookies, ua


def prepare(curl: pycurl.Curl, url: str, on_header=None) -> pycurl.Curl:
    """每次请求前调用：套上该 URL 的请求头、Cookie 和自定义 DNS

    on_header: 可选，逐行接收响应头的回调。它会和内置的 Set-Cookie 回调串联，
    不会因为覆盖 HEADERFUNCTION 而丢掉 Cookie 落库
    """
    _apply_headers(curl, url)
    _apply_resolve(curl, url)

    cookies = _cookie_header(url)
    site_cookie = _site_for(url)[1]
    if site_cookie:
        cookies = (site_cookie + '; ' + cookies) if cookies else site_cookie
    state = _cf_for(url)
    if state:
        # 人机校验通过后的 cookie（cf_clearance 等）与当时的 UA 必须成对使用
        extra = '; '.join('%s=%s' % (k, v) for k, v in state['cookies'].items())
        cookies = (cookies + '; ' + extra) if cookies else extra
        if state.get('ua'):
            curl.setopt(pycurl.USERAGENT, state['ua'])

    if cookies:
        curl.setopt(pycurl.COOKIE, cookies)
    else:
        # 清掉上一个文件残留的 Cookie，避免串域名
        curl.setopt(pycurl.COOKIE, "")

    cookie_cb = _make_header_cb(url) if cookie_manager() is not None else None
    if on_header is not None:
        def combined(line):
            on_header(line)
            if cookie_cb is not None:
                cookie_cb(line)
            return len(line)
        curl.setopt(pycurl.HEADERFUNCTION, combined)
    elif cookie_cb is not None:
        curl.setopt(pycurl.HEADERFUNCTION, cookie_cb)
    return curl


def drive(curl: pycurl.Curl, stop=None, slice: float = 0.2) -> None:
    """用 CurlMulti 驱动一个 easy handle，直到传完、被停止或出错。

    为什么不用 curl.perform()：主线程停在 C 里时 SIGINT 没有落点，连接阶段更没有回调可落。
    CurlMulti + select 每 `slice` 秒回一次 Python（`pycurl/src/multi.c:1430` do_multi_select），
    Ctrl+C 与 stop 都在这一跳落地。

    `running == 0` 不等于成功：回调返回 1 掐断、连接超时、对端断流都表现为这个值。
    错误只在消息队列里，必须 info_read 收尸（`pycurl/src/multi.c:1407`，错误项是
    `(handle, code, msg)`）。不收，被掐断的传输会被上层当成"正常结束"。
    """
    multi = pycurl.CurlMulti()
    multi.add_handle(curl)
    try:
        while True:
            _, running = multi.perform()
            if running == 0:
                break
            if stop is not None and stop.is_set():
                break
            multi.select(slice)

        while True:
            queued, _ok, failed = multi.info_read()
            for entry in failed:
                code = entry[1]
                if code == pycurl.E_ABORTED_BY_CALLBACK:
                    continue          # 自己掐的（停滞判死 / stop）：盘上字节由上层判
                raise pycurl.error(code, entry[2] if len(entry) > 2 else '')
            if queued == 0:
                break
    finally:
        try:
            multi.remove_handle(curl)
        except Exception:
            pass
        multi.close()
