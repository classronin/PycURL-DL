# cookie_manager.py - Cookie管理模块
import os
import sqlite3
import threading
import shutil
from pathlib import Path
from typing import List, Dict, Optional
import time

class CookieManager:
    """Cookie管理器，负责Cookie的存储、查询、备份和恢复"""
    
    def __init__(self, db_path: str = None, backup_path: str = None, auto_backup: bool = True):
        """初始化Cookie管理器"""
        if db_path is None:
            script_dir = Path(__file__).parent.parent
            db_path = script_dir / "data" / "cookies.db"
        
        if backup_path is None:
            script_dir = Path(__file__).parent.parent
            backup_path = script_dir / "data" / "cookies_backup.db"
        
        self.db_path = Path(db_path)
        self.backup_path = Path(backup_path)
        self.auto_backup = auto_backup
        self.lock = threading.Lock()
        
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self._check_and_restore()
    
    def _init_db(self):
        """初始化数据库"""
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS cookies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    domain TEXT NOT NULL,
                    name TEXT NOT NULL,
                    value TEXT NOT NULL,
                    path TEXT DEFAULT '/',
                    expires INTEGER DEFAULT 0,
                    secure INTEGER DEFAULT 0,
                    httponly INTEGER DEFAULT 0,
                    created_at INTEGER DEFAULT (strftime('%s', 'now')),
                    updated_at INTEGER DEFAULT (strftime('%s', 'now')),
                    UNIQUE(domain, name, path)
                )
            """)
            
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_domain ON cookies(domain)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_domain_name ON cookies(domain, name)")
            
            conn.commit()
            conn.close()
    
    def _check_and_restore(self):
        """检查并恢复数据库"""
        try:
            if not self.db_path.exists():
                if self.backup_path.exists():
                    shutil.copy(self.backup_path, self.db_path)
                else:
                    self._init_db()
                return
            
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            cursor.execute("PRAGMA integrity_check")
            result = cursor.fetchone()
            conn.close()
            
            if result and result[0] != "ok":
                if self.backup_path.exists():
                    shutil.copy(self.backup_path, self.db_path)
        except Exception as e:
            if self.backup_path.exists():
                shutil.copy(self.backup_path, self.db_path)
    
    def _backup_db(self):
        """备份数据库"""
        if not self.auto_backup:
            return
        try:
            if self.db_path.exists():
                shutil.copy(self.db_path, self.backup_path)
        except Exception as e:
            pass
    
    def add_cookie(self, domain: str, name: str, value: str, 
                   path: str = "/", expires: int = 0, 
                   secure: bool = False, httponly: bool = False) -> bool:
        """添加或更新Cookie"""
        try:
            with self.lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                
                cursor.execute("""
                    REPLACE INTO cookies 
                    (domain, name, value, path, expires, secure, httponly, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, strftime('%s', 'now'))
                """, (domain, name, value, path, expires, 
                      1 if secure else 0, 1 if httponly else 0))
                
                conn.commit()
                conn.close()
                self._backup_db()
                return True
        except Exception as e:
            return False
    
    def get_cookie(self, domain: str, name: str, path: str = "/") -> Optional[Dict]:
        """获取指定Cookie"""
        try:
            with self.lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                
                cursor.execute("""
                    SELECT domain, name, value, path, expires, secure, httponly
                    FROM cookies
                    WHERE domain = ? AND name = ? AND path = ?
                """, (domain, name, path))
                
                row = cursor.fetchone()
                conn.close()
                
                if row:
                    return {
                        "domain": row[0],
                        "name": row[1],
                        "value": row[2],
                        "path": row[3],
                        "expires": row[4],
                        "secure": bool(row[5]),
                        "httponly": bool(row[6])
                    }
                return None
        except Exception as e:
            return None
    
    def get_cookies_for_domain(self, domain: str) -> List[Dict]:
        """获取指定域名的所有Cookie"""
        try:
            with self.lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                
                cursor.execute("""
                    SELECT domain, name, value, path, expires, secure, httponly
                    FROM cookies
                    WHERE domain = ?
                    ORDER BY path, name
                """, (domain,))
                
                rows = cursor.fetchall()
                conn.close()
                
                return [{
                    "domain": row[0],
                    "name": row[1],
                    "value": row[2],
                    "path": row[3],
                    "expires": row[4],
                    "secure": bool(row[5]),
                    "httponly": bool(row[6])
                } for row in rows]
        except Exception as e:
            return []
    
    def delete_cookie(self, domain: str, name: str, path: str = "/") -> bool:
        """删除指定Cookie"""
        try:
            with self.lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                
                cursor.execute("""
                    DELETE FROM cookies
                    WHERE domain = ? AND name = ? AND path = ?
                """, (domain, name, path))
                
                conn.commit()
                conn.close()
                self._backup_db()
                return True
        except Exception as e:
            return False
    
    def delete_cookies_for_domain(self, domain: str) -> bool:
        """删除指定域名的所有Cookie"""
        try:
            with self.lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                
                cursor.execute("DELETE FROM cookies WHERE domain = ?", (domain,))
                
                conn.commit()
                conn.close()
                self._backup_db()
                return True
        except Exception as e:
            return False
    
    def clear_expired_cookies(self) -> int:
        """清理过期的Cookie"""
        try:
            with self.lock:
                current_time = int(time.time())
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                
                cursor.execute("""
                    SELECT COUNT(*) FROM cookies
                    WHERE expires > 0 AND expires < ?
                """, (current_time,))
                count = cursor.fetchone()[0]
                
                cursor.execute("""
                    DELETE FROM cookies
                    WHERE expires > 0 AND expires < ?
                """, (current_time,))
                
                conn.commit()
                conn.close()
                self._backup_db()
                return count
        except Exception as e:
            return 0
    
    def get_cookie_count(self) -> int:
        """获取Cookie总数"""
        try:
            with self.lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                
                cursor.execute("SELECT COUNT(*) FROM cookies")
                count = cursor.fetchone()[0]
                conn.close()
                
                return count
        except Exception as e:
            return 0
    
    def get_all_domains(self) -> List[str]:
        """获取所有有Cookie的域名"""
        try:
            with self.lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                
                cursor.execute("SELECT DISTINCT domain FROM cookies ORDER BY domain")
                rows = cursor.fetchall()
                conn.close()
                
                return [row[0] for row in rows]
        except Exception as e:
            return []
    
    def export_cookies(self, domain: str = None) -> List[Dict]:
        """导出Cookie"""
        try:
            with self.lock:
                conn = sqlite3.connect(self.db_path)
                cursor = conn.cursor()
                
                if domain:
                    cursor.execute("""
                        SELECT domain, name, value, path, expires, secure, httponly
                        FROM cookies
                        WHERE domain = ?
                        ORDER BY path, name
                    """, (domain,))
                else:
                    cursor.execute("""
                        SELECT domain, name, value, path, expires, secure, httponly
                        FROM cookies
                        ORDER BY domain, path, name
                    """)
                
                rows = cursor.fetchall()
                conn.close()
                
                return [{
                    "domain": row[0],
                    "name": row[1],
                    "value": row[2],
                    "path": row[3],
                    "expires": row[4],
                    "secure": bool(row[5]),
                    "httponly": bool(row[6])
                } for row in rows]
        except Exception as e:
            return []
