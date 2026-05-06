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
    def build_local_path(url: str, output_root: str, filename: str = None) -> Path:
        """
        根据URL和输出目录构建本地文件路径

        参数:
            url: URL地址
            output_root: 输出根目录
            filename: 可选的文件名（用于重命名）

        返回:
            Path: 本地文件路径
        """
        parsed = urlparse(url)
        url_path = unquote(parsed.path)

        if filename:
            ext = os.path.splitext(unquote(parsed.path))[1]
            filename = FileHandler.sanitize_filename(filename + ext)
            return Path(output_root) / filename

        if not url_path or url_path.endswith('/'):
            url_path += "index.html"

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
    def get_file_extension(url: str) -> str:
        """
        从URL中提取文件扩展名
        
        参数:
            url: URL地址
            
        返回:
            str: 文件扩展名（包含点），如果没有则返回空字符串
        """
        parsed = urlparse(url)
        path = unquote(parsed.path)
        return os.path.splitext(path)[1].lower()
    
    @staticmethod
    def is_image_file(url: str) -> bool:
        """
        判断URL是否指向图片文件
        
        参数:
            url: URL地址
            
        返回:
            bool: 是否为图片文件
        """
        ext = FileHandler.get_file_extension(url)
        image_extensions = ['.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.svg', '.ico']
        return ext in image_extensions
    
    @staticmethod
    def get_unique_filename(file_path: Path) -> Path:
        """
        获取唯一的文件名，如果文件已存在则添加数字后缀
        
        参数:
            file_path: 原始文件路径
            
        返回:
            Path: 唯一的文件路径
        """
        if not FileHandler.file_exists(file_path):
            return file_path
        
        # 文件已存在，添加数字后缀
        counter = 1
        stem = file_path.stem
        suffix = file_path.suffix
        parent = file_path.parent
        
        while True:
            new_name = f"{stem}_{counter}{suffix}"
            new_path = parent / new_name
            if not FileHandler.file_exists(new_path):
                return new_path
            counter += 1
            # 防止无限循环
            if counter > 10000:
                raise RuntimeError("无法生成唯一文件名")
