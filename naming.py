# naming.py - 文件名后缀推断：Content-Type + 文件头魔数（只在名字没有后缀时用）
from pathlib import Path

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


def sniff_suffix(path) -> str:
    """读文件头猜后缀：给没有 Content-Type/Content-Disposition 的分段下载兜底"""
    try:
        with open(path, 'rb') as f:
            head = f.read(64)
    except OSError:
        return ''
    if len(head) >= 12 and head[4:8] == b'ftyp':
        brand = head[8:12]
        if brand == b'qt  ':
            return '.mov'
        if brand in (b'M4A ', b'M4B '):
            return '.m4a'
        return '.mp4'
    if head.startswith(b'\x1aE\xdf\xa3'):
        return '.webm' if b'webm' in head.lower() else '.mkv'
    if head.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if head.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    if head.startswith((b'GIF87a', b'GIF89a')):
        return '.gif'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return '.webp'
    if head[:4] == b'RIFF' and head[8:12] == b'WAVE':
        return '.wav'
    if head.startswith(b'%PDF'):
        return '.pdf'
    if head.startswith(b'PK\x03\x04'):
        return '.zip'
    if head.startswith(b'7z\xbc\xaf\x27\x1c'):
        return '.7z'
    if head.startswith(b'Rar!'):
        return '.rar'
    if head.startswith(b'fLaC'):
        return '.flac'
    if head.startswith(b'OggS'):
        return '.ogg'
    if head.startswith(b'ID3'):
        return '.mp3'
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return '.mp3'
    if len(head) > 188 and head[0] == 0x47 and head[188] == 0x47:
        return '.ts'
    return ''


def extension_for(path, ctype: str = '') -> str:
    """先信 Content-Type，再信文件头"""
    return suffix_for_ctype(ctype) or sniff_suffix(path)


def ensure_suffix(path: Path, ctype: str = '') -> Path:
    """名字没有后缀时补一个；已有后缀原样返回"""
    path = Path(path)
    if path.suffix:
        return path
    ext = extension_for(path, ctype)
    return path.with_name(path.name + ext) if ext else path