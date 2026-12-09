# utils/fmt.py - 尺寸/速率/剩余时间的统一格式化
import math


def format_size(size: float) -> str:
    if size >= 1024 ** 3:
        return f"{size / (1024 ** 3):.2f} GB"
    if size >= 1024 ** 2:
        return f"{size / (1024 ** 2):.2f} MB"
    if size >= 1024:
        return f"{size / 1024:.2f} KB"
    return f"{size:.0f} B"


def format_speed(bytes_per_sec: float) -> str:
    if bytes_per_sec >= 1024 ** 2:
        return f"{bytes_per_sec / (1024 ** 2):.2f} MB/s"
    if bytes_per_sec >= 1024:
        return f"{bytes_per_sec / 1024:.2f} KB/s"
    return f"{bytes_per_sec:.2f} B/s"


def format_eta(seconds: float) -> str:
    """剩余时间：135d23h59m59s / 1m30s / 59s；未知或无效返回 --"""
    if seconds is None:
        return '--'
    try:
        seconds = float(seconds)
    except (TypeError, ValueError):
        return '--'
    if math.isnan(seconds) or math.isinf(seconds) or seconds < 0:
        return '--'
    total = int(seconds)
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d{hours}h{minutes}m{secs}s"
    if hours:
        return f"{hours}h{minutes}m{secs}s"
    if minutes:
        return f"{minutes}m{secs}s"
    return f"{secs}s"


def format_elapsed(seconds: float) -> str:
    """已用时长：60 秒内保留毫秒（7.616s），超过则折成 1m52s / 1h2m5s"""
    try:
        seconds = float(seconds)
    except (TypeError, ValueError):
        return '--'
    value = round(seconds, 3)
    if value < 60:
        return f"{seconds:.3f}s"
    return format_eta(value)
