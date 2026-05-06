# dns_resolver.py - DNS解析模块
from typing import Dict, Optional
import time
import socket
import threading


class DNSResolver:
    """DNS解析器，支持自定义DNS解析和DNS缓存"""
    
    def __init__(self):
        """初始化DNS解析器"""
        self.custom_dns = {}  # 自定义DNS映射
        self.dns_cache = {}   # DNS缓存
        self.cache_ttl = 300  # 缓存生存时间（秒）
        self.lock = threading.Lock()
    
    def add_custom_dns(self, domain: str, ip: str):
        """
        添加自定义DNS映射
        
        参数:
            domain: 域名
            ip: IP地址
        """
        with self.lock:
            self.custom_dns[domain.lower()] = ip
            # 清除该域名的缓存
            if domain.lower() in self.dns_cache:
                del self.dns_cache[domain.lower()]
    
    def remove_custom_dns(self, domain: str):
        """
        删除自定义DNS映射
        
        参数:
            domain: 域名
        """
        with self.lock:
            domain_lower = domain.lower()
            if domain_lower in self.custom_dns:
                del self.custom_dns[domain_lower]
            # 清除该域名的缓存
            if domain_lower in self.dns_cache:
                del self.dns_cache[domain_lower]
    
    def get_custom_dns(self, domain: str) -> Optional[str]:
        """
        获取域名的自定义DNS映射
        
        参数:
            domain: 域名
            
        返回:
            str: IP地址，如果不存在则返回None
        """
        with self.lock:
            return self.custom_dns.get(domain.lower())
    
    def resolve(self, domain: str) -> Optional[str]:
        """
        解析域名到IP地址
        
        参数:
            domain: 域名
            
        返回:
            str: IP地址，如果解析失败则返回None
        """
        domain_lower = domain.lower()
        
        # 首先检查自定义DNS
        with self.lock:
            if domain_lower in self.custom_dns:
                return self.custom_dns[domain_lower]
            
            # 检查缓存
            if domain_lower in self.dns_cache:
                ip, timestamp = self.dns_cache[domain_lower]
                # 检查缓存是否过期
                if time.time() - timestamp < self.cache_ttl:
                    return ip
                else:
                    # 缓存过期，删除
                    del self.dns_cache[domain_lower]
        
        # 执行DNS解析
        try:
            ip = socket.gethostbyname(domain)
            # 更新缓存
            with self.lock:
                self.dns_cache[domain_lower] = (ip, time.time())
            return ip
        except socket.gaierror:
            return None
    
    def clear_cache(self):
        """清除DNS缓存"""
        with self.lock:
            self.dns_cache.clear()
    
    def set_cache_ttl(self, ttl: int):
        """
        设置DNS缓存的生存时间
        
        参数:
            ttl: 生存时间（秒）
        """
        with self.lock:
            self.cache_ttl = ttl
            # 清除缓存，因为TTL改变了
            self.dns_cache.clear()
    
    def get_cache_info(self) -> Dict[str, Dict]:
        """
        获取DNS缓存信息
        
        返回:
            dict: 缓存信息字典
        """
        with self.lock:
            cache_info = {}
            for domain, (ip, timestamp) in self.dns_cache.items():
                cache_info[domain] = {
                    "ip": ip,
                    "age": time.time() - timestamp,
                    "ttl": self.cache_ttl
                }
            return cache_info
