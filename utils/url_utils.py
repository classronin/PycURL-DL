# url_utils.py - IRI 转 URI
# libcurl 的 CURLOPT_URL 只接受 ASCII（它直接把这个字符串当 URI 用），
# 带中文、空格、全角符号的路径必须在交给 setopt 之前百分号编码。
# 不编码的表现就是：UnicodeEncodeError: 'ascii' codec can't encode characters
# （pycurl 在 setopt 时把 str 按 ascii 编成 wchar/char 交给 libcurl）。
#
# 只做"把非 ASCII 变成 %XX"，对本来就是 ASCII 的 URL 原样返回（幂等）。
# '%' 放进 safe，避免把用户已经写好的 %E6%B5%8B 二次编码成 %25E6...
from urllib.parse import quote, urlsplit, urlunsplit

_PATH_SAFE = "/%:@!$&'()*+,;=~-._"
_QUERY_SAFE = "/?%:@!$&'()*+,;=~-._"

# Content-Type → 后缀。只在"URL 的最后一段没有后缀、服务器也没给文件名"时用，
# 目的是让盘上落的就是一个能双击打开的文件，而不是一个叫 download 的无后缀壳。
# 依据：RFC 6838 的媒体类型；不猜编码，只给最常见的那些。
_CTYPE_EXT = {
    'video/mp4': '.mp4',
    'video/webm': '.webm',
    'video/quicktime': '.mov',
    'video/x-matroska': '.mkv',
    'video/mp2t': '.ts',
    'image/jpeg': '.jpg',
    'image/png': '.png',
    'image/webp': '.webp',
    'image/gif': '.gif',
    'image/avif': '.avif',
    'audio/mpeg': '.mp3',
    'audio/mp4': '.m4a',
    'audio/ogg': '.ogg',
    'application/pdf': '.pdf',
    'application/zip': '.zip',
    'application/json': '.json',
    'text/html': '.html',
    'text/plain': '.txt',
}


def suffix_for_ctype(ctype: str) -> str:
    """按 Content-Type 猜后缀；认不出来就不加（宁可不加，也不加错）"""
    if not ctype:
        return ''
    return _CTYPE_EXT.get(ctype.split(';')[0].strip().lower(), '')


def named_path(base, disposition=None, ctype=None):
    """决定最终文件名：服务器给的真名 > URL 最后一段；两者都没后缀就按 Content-Type 补。

    为什么要提前定：文件是在"写第一个字节"那一刻才创建的（见 LazyWriter），
    所以中断的下载也已经是正确的名字，而不是叫 download 的半成品。
    """
    from pathlib import Path

    name = None
    if disposition:
        name = Path(str(disposition)).name
    path = Path(base) if name is None else (Path(base).parent / name)
    if not path.suffix:
        ext = suffix_for_ctype(ctype)
        if ext:
            path = path.with_name(path.name + ext)
    return path


def to_ascii(url: str) -> str:
    """把 IRI 变成 libcurl 能吃的 URI；已经是 ASCII 就原样返回"""
    if not url or url.isascii():
        return url

    parts = urlsplit(url)

    netloc = parts.netloc
    if not netloc.isascii():
        # 主机名走 IDNA（punycode），端口原样保留
        head, sep, tail = netloc.rpartition(':')
        if sep and tail.isdigit():
            host, port = head, tail
        else:
            host, sep, port = netloc, '', ''
        netloc = host.encode('idna').decode('ascii') + sep + port

    return urlunsplit((
        parts.scheme,
        netloc,
        quote(parts.path, safe=_PATH_SAFE),
        quote(parts.query, safe=_QUERY_SAFE),
        quote(parts.fragment, safe=_QUERY_SAFE),
    ))
