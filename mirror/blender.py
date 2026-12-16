# mirror/blender.py - download.blender.org/release 走阿里云镜像
import config


def matches(url: str) -> bool:
    return bool(config.USE_BLENDER_MIRROR
                and url.startswith('https://download.blender.org/release/'))


def candidates(url: str):
    url = url.rstrip('/')
    # download.blender.org 是 Cloudflare managed challenge（不是 Range/镜像问题），
    # 站点本身给不了裸连接；阿里云 mirror 是同一 release 树，路径多一段 /blender
    mirrored = url.replace('https://download.blender.org/release/',
                           config.BLENDER_MIRROR_ROOT + '/release/', 1)
    return [mirrored, url]