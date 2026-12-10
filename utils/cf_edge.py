# utils/cf_edge.py - 给 Cloudflare 站点挑一条 RTT 更低的边缘地址
#
# 机制只有一条：CURLOPT_RESOLVE。依据 docs/libcurl/opts/CURLOPT_RESOLVE.md：
#   "Pass a pointer to a linked list of strings with hostname resolve information to use
#    for requests with this handle"，格式 "+HOST:PORT:ADDRESS[,ADDRESS]"，
#   "This option effectively populates the DNS cache with entries for the host+port pair"。
# 也就是说：不写 hosts 文件、不改系统 DNS、不装任何服务，只在本进程的 handle 上生效。
#
# 为什么小文件（131KB）值得做这件事：tls/ttfb 是"每个 RTT 的乘法"，不是加法。
# 实测 booru 的 cf-ray 落在 LAX，conn 0.24s；同样 131KB 在 240ms RTT 上连慢启动都跑不完。
# 把边缘换近，等于把每个 RTT 都缩短，不需要动分段阈值（aria2/Surge 都不给小文件多连接）。
import socket
from urllib.parse import urlparse

import pycurl

import config

_PICK = {}          # (host, port) -> ip or None，进程内只挑一次
_BUSY = {'on': False}
_PROBE_PORT = 443


def _dns_ips(host, port):
    """系统 DNS 给的地址，作为基线候选"""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError:
        return []
    out = []
    for info in infos:
        ip = info[4][0]
        if ip not in out:
            out.append(ip)
    return out


def _rtt_table(host, port, ips, timeout):
    """一次 multi 轮询量完所有候选的握手时间：CONNECT_ONLY=1 只建连+握手，不取正文"""
    multi = pycurl.CurlMulti()
    handles = {}
    for ip in ips:
        c = pycurl.Curl()
        try:
            c.setopt(pycurl.URL, 'https://%s:%d/' % (host, port))
            c.setopt(pycurl.RESOLVE, ['%s:%d:%s' % (host, port, ip)])
            c.setopt(pycurl.CONNECT_ONLY, 1)
            c.setopt(pycurl.NOSIGNAL, 1)
            c.setopt(pycurl.CONNECTTIMEOUT_MS, int(timeout * 1000))
            c.setopt(pycurl.TIMEOUT_MS, int(timeout * 1000))
        except Exception:
            c.close()
            continue
        multi.add_handle(c)
        handles[c] = ip

    table = {}
    try:
        deadline = timeout * 3
        waited = 0.0
        while True:
            _ret, running = multi.perform()
            if running == 0:
                break
            multi.select(0.05)
            waited += 0.05
            if waited > deadline:
                break
        for code, _msg, handle in multi.info_read()[2]:
            ip = handles.get(handle)
            if ip is None:
                continue
            if code == 0:
                table[ip] = float(handle.getinfo(pycurl.CONNECT_TIME))
    finally:
        for c in handles:
            try:
                multi.remove_handle(c)
            except Exception:
                pass
            try:
                c.close()
            except Exception:
                pass
        multi.close()
    return table


def pick(host, port=_PROBE_PORT):
    """返回要钉住的地址；不值得钉就返回 None。同一 host 只算一次"""
    key = (host, port)
    if key in _PICK:
        return _PICK[key]
    if _BUSY['on']:
        return None

    result = None
    _BUSY['on'] = True
    try:
        extra = [ip for ip in getattr(config, 'CF_EDGE_IPS', [])]
        if not extra:
            # 没有额外候选时，剩下的候选只有站点自己的 A 记录（通常同一边缘），
            # 挑它等于没挑，白付一次握手时间。直接返回，不探。
            result = None
        else:
            baseline_ips = _dns_ips(host, port)
            ips = baseline_ips + [ip for ip in extra if ip not in baseline_ips]
            table = _rtt_table(host, port, ips, float(getattr(config, 'CF_EDGE_TIMEOUT', 1.0)))
            if table:
                best_ip = min(table, key=table.get)
                base = min((table[ip] for ip in baseline_ips if ip in table), default=None)
                margin = float(getattr(config, 'CF_EDGE_MARGIN', 0.75))
                # 只有明显更快才钉：钉错了比不钉更糟（实测见 AGENTS.md）
                if base is None or (table[best_ip] < base * margin and best_ip not in baseline_ips):
                    result = best_ip
                elif base is not None and table[best_ip] < base * margin:
                    result = best_ip
    except Exception:
        result = None
    finally:
        _BUSY['on'] = False
    _PICK[key] = result
    return result


def apply(curl, url):
    """给 handle 挂上 RESOLVE。非 CF 站点、取不到更快的边缘时什么都不做"""
    if not getattr(config, 'ENABLE_CF_EDGE', False):
        return
    try:
        parts = urlparse(url)
        host = parts.hostname
        if not host:
            return
        port = parts.port or (443 if parts.scheme == 'https' else 80)
        ip = pick(host, port)
        if ip:
            curl.setopt(pycurl.RESOLVE, ['%s:%d:%s' % (host, port, ip)])
    except Exception:
        return
