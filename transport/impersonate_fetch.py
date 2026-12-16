# -*- coding: utf-8 -*-
"""用 curl_cffi 的浏览器指纹跑一趟单连接下载；跑不通就返回 None，让原来那条路继续。

它改的是什么（文档，不是代码推测）：
  docs/impersonate/fingerprint.rst:5-16
      「According to the RFC, there are many valid combinations. But in reality, browser
      vendors tend to use fixed combinations, and these combinations can be used identify
      if the request is from a certain browser or an automated script」——指纹就是那份
      固定的扩展/套件组合，摘要叫 JA3；http/2 那层叫 Akamai 指纹。
  docs/impersonate/targets.rst:4-7
      「Browser versions will be added only when their fingerprints change. If you see a
      version, e.g. chrome122, was skipped, you can simply impersonate it with your own
      headers and the previous version」——所以本机 Firefox 162 直接用 firefox160，
      再把自己的 UA 报成 162，这就是文档给的做法，不是折中。
  docs/impersonate/targets.rst:107-108
      「The firefox160 target uses the Windows 10 profile ... Firefox 153, 154, 155 and 160
      do not include dedicated HTTP/3 fingerprints」——没有 HTTP/3 指纹，所以只走 HTTP/2。
  docs/impersonate/faq.rst:78-83
      「Can I change JavaScript fingerprints with this library? No, you can not.」
      ——要跑 JS 的那种人机校验，这个库不解决，别指望。
  docs/impersonate/faq.rst:61-65
      「most websites use an allowlist, not a blocklist」——所以不要随机指纹，
      固定一套像真人的组合才有意义。

为什么放在最前面：booru.borvar.art 卡在握手不完成（DECISIONS D01/D13），
地址换过（D14）、分区换过（D14）、指纹没换过。这一层只做这一件事。

它不是新引擎，只是一件外套：
  - 只在 config.IMPERSONATE 非空、且 curl_cffi 装得上时启用；
  - 任何异常都返回 None，调用方照旧走 pycurl（分段 / 单连接 / 续传），一行状态都不改；
  - 已经有字节就 Range 续，服务端不认 Range（回 200）就从头写，不接在半截后面。
"""

import config

BIG_READ = 86400          # 读阶段预算：curl_cffi 把 tuple 第二项并进总超时，给足一天


def _target():
    return getattr(config, 'IMPERSONATE', '') or ''


def available():
    """库在不在；不在就静默跳过，不影响原路径"""
    try:
        import curl_cffi  # noqa: F401
        return True
    except Exception:
        return False


def _disp_name(value):
    """Content-Disposition 里的文件名（RFC 6266/5987 的 filename* 优先），交给 download 里那一份实现"""
    if not value:
        return None
    from delivery import filename_from_disposition as _filename_from_disposition
    return _filename_from_disposition(value)


def _total_from(headers, offset):
    """总长：200 看 content-length，206 看 content-range 的 /总长"""
    value = headers.get('content-range') or ''
    if '/' in value:
        tail = value.rsplit('/', 1)[1].strip()
        if tail.isdigit():
            return int(tail)
    value = headers.get('content-length') or ''
    if value.isdigit():
        return int(value) + offset
    return 0


def try_download(url, path, progress=None, stop=None):
    """返回 ('ok', content_disposition) / ('aborted', None) / None

    None 的含义是"这一层没用上或不成立"，调用方必须继续走原来的路。
    """
    target = _target()
    if not target or not available():
        return None

    from curl_cffi import requests as creq
    from transport import curl_session
    from utils import firefox_cookies

    # 只带站点覆盖头（Referer/Origin 之类）和 Cookie；Accept / Accept-Encoding 这些
    # 交给指纹自带的默认头——我们的全局头是 Chrome 味的 "gzip, deflate, br"，
    # 配 Firefox 的 ClientHello 是自相矛盾（faq.rst:90-95 说的就是要同一支浏览器的头）。
    headers, cookies, ua = curl_session.client_state(url, site_only=True)
    if not ua:
        ua = firefox_cookies.user_agent()      # 本机真版本（162.0），不是 config 里那个 Chrome
    if ua:
        headers['User-Agent'] = ua
    if cookies:
        headers['Cookie'] = cookies

    offset = path.stat().st_size if path.exists() else 0
    if offset:
        headers['Range'] = 'bytes=%d-' % offset

    total = 0
    done = offset
    response = None
    observer = None
    written = target
    try:
        with creq.Session(impersonate=target,
                          timeout=(config.CONNECT_TIMEOUT, BIG_READ),
                          doh_url=(getattr(config, 'DOH_URL', '') or None)) as session:
            response = session.get(url, headers=headers, stream=True,
                                   allow_redirects=True, verify=True)
            status = response.status_code
            if status == 416:
                # 盘上那份已经不小于服务端那份，交给上层按"已完整"收尾
                return ('ok', response.headers.get('content-disposition'))
            if status not in (200, 206):
                return None
            if status == 200 and offset:
                offset = 0                      # 服务端不认 Range：从头写
                done = 0
            total = _total_from(response.headers, offset)
            mode = 'ab' if offset else 'wb'
            # 名字在这一刻就能定：响应头已经在手（Content-Disposition / Content-Type），
            # 正文还没开始写。定完再写，中断的下载也是正确的名字。
            disposition = response.headers.get('content-disposition')
            from utils.url_utils import named_path
            from utils.file_handler import FileHandler
            target = named_path(path, _disp_name(disposition), response.headers.get('content-type'))
            written = target
            FileHandler.ensure_directory(target)
            if progress is not None:
                from utils.console import ProgressObserver

                def _sample_progress(final=False):
                    try:
                        done_now = target.stat().st_size if target.exists() else 0
                    except OSError:
                        return
                    if final and hasattr(progress, 'final'):
                        progress.final(done_now, total or 0)
                    else:
                        progress.update(done_now, total or 0)

                observer = ProgressObserver(
                    _sample_progress, final=lambda: _sample_progress(True)).start()
            with open(target, mode, buffering=1024 * 1024) as handle:
                for block in response.iter_content(chunk_size=65536):
                    if stop is not None and stop.is_set():
                        return ('aborted', None, written)
                    if block:
                        handle.write(block)
                        done += len(block)
    except Exception:
        # 握手还是不通、或者库自己报错：原路继续，盘上已有的字节不动
        return None
    finally:
        if observer is not None:
            observer.stop()

    disposition = response.headers.get('content-disposition') if response is not None else None
    return ('ok', disposition, written)
