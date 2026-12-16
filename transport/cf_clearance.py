# core/cf_clearance.py - Cloudflare 通行证（直接复用 Firefox 已有 cookie）
# 原理：Firefox 的 cookie 明文存在 cookies.sqlite 里，cf_clearance 只对“签发时的 UA”有效，
#       所以读 cookie 的同时按 Firefox 版本拼出同一个 UA，成对交给 pycurl。
#       全程不启动浏览器、不弹窗。
import sys
import threading
from urllib.parse import urlparse

import config
from transport import curl_session
from utils import firefox_cookies

_lock = threading.Lock()
_cache = {}   # host -> {'cookies': {}, 'ua': str}


def is_challenge(headers: dict) -> bool:
    return str((headers or {}).get('cf-mitigated', '')).lower() == 'challenge'


def _resolve(host: str):
    cookies, profile = firefox_cookies.cookies_for_host(host)
    if not cookies:
        return None
    ua = getattr(config, 'CF_USER_AGENT', '') or firefox_cookies.user_agent(profile)
    if not ua:
        print('Cannot read Firefox version; cf_clearance needs the matching UA, skipped', flush=True)
        return None
    return {'cookies': cookies, 'ua': ua}


def ensure_clearance(url: str, quiet: bool = False) -> bool:
    """
    从本机 Firefox 缓存里取该域名的 cf_clearance + 配套 UA，注入 curl_session。
    返回是否拿到（拿到不代表一定放行，cookie 过期/UA 变过仍可能 403）。
    """
    if not getattr(config, 'ENABLE_CF_CLEARANCE', False):
        return False
    host = (urlparse(url).hostname or '').lower()
    if not host:
        return False

    with _lock:
        entry = _cache.get(host)
        if entry is None:
            entry = _resolve(host)
            if entry is None:
                if not quiet:
                    print('No cf_clearance for %s in Firefox; open the site in Firefox once' % host,
                          file=sys.stderr, flush=True)
                return False
            _cache[host] = entry
        curl_session.set_cf_clearance(host, entry['cookies'], entry['ua'])
    return True
