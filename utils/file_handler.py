# file_handler.py - 文件处理模块
import os
import re
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import urlparse, unquote
import config


class FileHandler:
    """文件处理器，负责文件路径处理、命名规则等"""
    
    # Windows文件名非法字符
    INVALID_CHARS = r'[<>:"/\\|?*]'
    
    # 文件名最大长度（Windows限制）
    MAX_FILENAME_LENGTH = 255
    
    @staticmethod
    def sanitize_filename(filename: str) -> str:
        """
        清理文件名，移除非法字符
        
        参数:
            filename: 原始文件名
            
        返回:
            str: 清理后的文件名
        """
        # 替换非法字符为下划线
        filename = re.sub(FileHandler.INVALID_CHARS, '_', filename)
        
        # 限制文件名长度
        if len(filename) > FileHandler.MAX_FILENAME_LENGTH:
            # 保留扩展名
            name, ext = os.path.splitext(filename)
            # 截断名称部分
            max_name_length = FileHandler.MAX_FILENAME_LENGTH - len(ext)
            filename = name[:max_name_length] + ext
        
        return filename
    
    @staticmethod
    def build_local_path(url: str, output_root: str) -> Path:
        """
        根据URL和输出目录构建本地文件路径
        
        参数:
            url: URL地址
            output_root: 输出根目录
            
        返回:
            Path: 本地文件路径
        """
        parsed = urlparse(url)
        url_path = unquote(parsed.path)
        
        # 尾部斜杠不代表"目录"：取最后一个非空段当文件名（真名稍后由 Content-Disposition 覆盖）
        segments = [part for part in url_path.split('/') if part]
        if not segments:
            segments = ['index.html']
        url_path = '/'.join(segments)
        
        # 提取文件名
        filename = os.path.basename(url_path)
        filename = FileHandler.sanitize_filename(filename)
        
        # 根据命名规则构建路径
        if config.NAMING == "flat":
            # 所有文件保存在同一目录下
            return Path(output_root) / filename
        elif config.NAMING == "preserve":
            # 保留URL中的完整目录结构
            safe_path = os.path.normpath(url_path.lstrip('/'))
            safe_path = re.sub(FileHandler.INVALID_CHARS, '_', safe_path)
            return Path(output_root) / safe_path
        elif config.NAMING == "levels":
            # 保留URL中的最后N级目录结构
            parts = [p for p in url_path.split('/') if p]
            keep = parts[-config.DIR_LEVELS:] if config.DIR_LEVELS < len(parts) else parts
            # 清理每个部分的非法字符
            keep = [FileHandler.sanitize_filename(p) for p in keep]
            return Path(output_root).joinpath(*keep)
        else:
            # 默认使用flat模式
            return Path(output_root) / filename
    
    @staticmethod
    def ensure_directory(file_path: Path) -> None:
        """
        确保文件所在的目录存在
        
        参数:
            file_path: 文件路径
        """
        file_path.parent.mkdir(parents=True, exist_ok=True)
    
    @staticmethod
    def get_file_size(file_path: Path) -> int:
        """
        获取文件大小
        
        参数:
            file_path: 文件路径
            
        返回:
            int: 文件大小（字节），如果文件不存在则返回0
        """
        try:
            return file_path.stat().st_size
        except (FileNotFoundError, OSError):
            return 0
    
    @staticmethod
    def file_exists(file_path: Path) -> bool:
        """
        检查文件是否存在
        
        参数:
            file_path: 文件路径
            
        返回:
            bool: 文件是否存在
        """
        return file_path.exists() and file_path.is_file()
    
    @staticmethod
    def is_complete(file_path: Path):
        """
        本地判断文件是否已经下载完整，零网络请求

        依据容器自带的长度字段或结束标记：
            WebP   RIFF 头里的 chunk size + 8 == 实际字节数
            PNG    尾部有 IEND 块
            JPEG   尾部有 FFD9 结束符
            GIF    最后一个字节是 0x3B
            ZIP    尾部有中央目录结束记录 PK\\x05\\x06

        返回:
            True  完整
            False 明显残缺（0 字节、长度不符、缺结束标记）
            None  无法判断（未知格式），调用方自行决定
        """
        try:
            size = file_path.stat().st_size
        except OSError:
            return False
        if size <= 0:
            return False
        try:
            with open(file_path, 'rb') as f:
                head = f.read(16)
                if size >= 12 and head[:4] == b'RIFF' and head[8:12] == b'WEBP':
                    declared = int.from_bytes(head[4:8], 'little') + 8
                    return declared == size
                if head[:8] == b'\x89PNG\r\n\x1a\n':
                    f.seek(max(0, size - 12))
                    return b'IEND' in f.read(12)
                if head[:2] == b'\xff\xd8':
                    f.seek(max(0, size - 2))
                    if f.read(2) == b'\xff\xd9':
                        return True
                    f.seek(max(0, size - 64))
                    return b'\xff\xd9' in f.read(64)
                if head[:6] in (b'GIF87a', b'GIF89a'):
                    f.seek(size - 1)
                    return f.read(1) == b';'
                if head[:4] == b'PK\x03\x04':
                    f.seek(max(0, size - 65557))
                    return b'PK\x05\x06' in f.read()
        except OSError:
            return None
        return None
