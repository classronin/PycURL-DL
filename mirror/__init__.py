# mirror/__init__.py - 只负责"同一个资源有哪些候选地址"，不负责下载
from mirror import blender, github, huggingface


def candidates(url: str):
    """按站点规则返回候选地址（优先级排列）；没有规则的返回原地址"""
    for mod in (huggingface, blender, github):
        if mod.matches(url):
            return mod.candidates(url)
    return [url.rstrip('/')]