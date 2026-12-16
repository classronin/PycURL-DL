# mirror/huggingface.py - huggingface.co 换域名到 hf-mirror.com
import config


def matches(url: str) -> bool:
    return bool(config.USE_HF_MIRROR and 'huggingface.co' in url)


def candidates(url: str):
    url = url.rstrip('/')
    # hf-mirror.com 只换域名、路径不变；镜像在前
    return [url.replace('huggingface.co', config.HF_MIRROR_HOST), url]