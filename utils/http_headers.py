# http_headers.py - HTTP请求头管理模块
from typing import Dict, List, Optional


class HeaderManager:
    """HTTP请求头管理器，负责管理和应用自定义HTTP请求头"""
    
    # 常用User-Agent列表
    COMMON_USER_AGENTS = [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) Gecko/20100101 Firefox/121.0",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Safari/605.1.15",
    ]
    
    # 常用请求头
    DEFAULT_HEADERS = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip, deflate, br",
        "Connection": "keep-alive",
        "Upgrade-Insecure-Requests": "1",
        "Cache-Control": "max-age=0",
    }
    
    def __init__(self, user_agent: str = None, custom_headers: Dict[str, str] = None):
        """
        初始化请求头管理器
        
        参数:
            user_agent: 自定义User-Agent，如果为None则使用默认值
            custom_headers: 自定义请求头字典
        """
        self.user_agent = user_agent or self.COMMON_USER_AGENTS[0]
        self.custom_headers = custom_headers or {}
    
    def get_headers(self, url: str = None) -> Dict[str, str]:
        """
        获取完整的请求头字典
        
        参数:
            url: 目标URL，可用于根据URL调整请求头
            
        返回:
            dict: 完整的请求头字典
        """
        # 合并默认请求头和自定义请求头
        headers = self.DEFAULT_HEADERS.copy()
        headers.update(self.custom_headers)
        
        # 添加User-Agent
        headers["User-Agent"] = self.user_agent
        
        # 根据URL调整请求头（未来可扩展）
        if url:
            headers = self._adjust_headers_for_url(headers, url)
        
        return headers
    
    def _adjust_headers_for_url(self, headers: Dict[str, str], url: str) -> Dict[str, str]:
        """
        根据URL调整请求头
        
        参数:
            headers: 原始请求头
            url: 目标URL
            
        返回:
            dict: 调整后的请求头
        """
        # 这里可以根据URL的特点调整请求头
        # 例如，对于图片资源，可以添加特定的Accept头
        if any(ext in url.lower() for ext in ['.jpg', '.jpeg', '.png', '.gif', '.webp', '.svg']):
            headers["Accept"] = "image/webp,image/apng,image/*,*/*;q=0.8"
        
        return headers
    
    def set_user_agent(self, user_agent: str):
        """
        设置User-Agent
        
        参数:
            user_agent: 新的User-Agent字符串
        """
        self.user_agent = user_agent
    
    def add_header(self, key: str, value: str):
        """
        添加或更新一个自定义请求头
        
        参数:
            key: 请求头名称
            value: 请求头值
        """
        self.custom_headers[key] = value
    
    def remove_header(self, key: str):
        """
        删除一个自定义请求头
        
        参数:
            key: 要删除的请求头名称
        """
        if key in self.custom_headers:
            del self.custom_headers[key]
    
    def clear_custom_headers(self):
        """清除所有自定义请求头"""
        self.custom_headers = {}
    
    def get_custom_headers(self) -> Dict[str, str]:
        """获取所有自定义请求头"""
        return self.custom_headers.copy()
