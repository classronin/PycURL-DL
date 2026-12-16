# sources.py - 来源规则：按 URL 形状登记第三方/插件抓到的直链需要的请求上下文
# 只登记站点级请求头，不解析网页、不下载；解析器在 channels/，文件命名在 naming.py。
from urllib.parse import urlparse

BILIBILI_CDN_REFERER = 'https://www.bilibili.com/video/'


def is_bilibili_cdn(url: str) -> bool:
    """B 站 CDN / PCDN 直链（可能挂在第三方域名上，例如 edge.mountaintoys.cn）"""
    parts = urlparse(url)
    host = (parts.hostname or '').lower()
    path = parts.path.lower()
    if host.endswith(('bilivideo.com', 'bilivideo.cn', 'hdslb.com', 'biliapi.net')):
        return True
    # 猫抓等插件复制出来的 m4s 直链：/upgcxcode/.../*.m4s
    return '/upgcxcode/' in path and (path.endswith('.m4s') or path.endswith('.mp4'))


def apply(url: str) -> None:
    """下载前调用：登记该 URL 所属来源需要的请求头"""
    if not url:
        return
    if is_bilibili_cdn(url):
        host = (urlparse(url).hostname or '').lower()
        if host:
            from transport import curl_session
            # CDN 只认 /video/ 路径下的 Referer；根路径 https://www.bilibili.com/ 仍 403
            curl_session.set_site_headers(host, {'Referer': BILIBILI_CDN_REFERER})