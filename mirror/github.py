# mirror/github.py - github.com 直连优先，失败再轮到镜像
import config


def matches(url: str) -> bool:
    return bool(config.USE_GITHUB_MIRROR and 'github.com' in url)


def candidates(url: str):
    url = url.rstrip('/')
    stripped = url.replace('https://', '').replace('http://', '')
    urls = [url]   # 原始地址优先（Surge workerMirrors 的 primary 就是 rawurl）；镜像只做故障转移
    for mirror in config.GITHUB_MIRRORS:
        # gh-proxy.com 的形状是 https://gh-proxy.com/github.com/...，其余是 https://镜像/https://github.com/...
        urls.append(mirror + (stripped if 'gh-proxy.com' in mirror else url))
    return urls