"""应用层用户存储（Phase B P7，2026-08-19）——UserStore 正典位置。

通用认证基础设施（密码哈希 / TokenSigner / RateLimiter / resolve_auth_mode）在
engine/auth.py；UserStore 是应用角色模型（管理员/学员，多账户档案），属教学应用层。
此处同时 re-export 通用认证（core/auth.py 兼容层按名聚合）。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time

from luna_agent.engine.auth import (  # noqa: F401 —— 兼容 re-export
    AuthModeError,
    RateLimiter,
    TokenSigner,
    check_password,
    hash_password,
    resolve_auth_mode,
    verify_password_hash,
)

_USERNAME_RE = re.compile(r"^[\w\u4e00-\u9fff-]{2,32}$")


class UserStore:
    """多用户存储：auth_users.json（{admin, users: {username: {hash, created, role}}}）。

    首个注册用户 = 管理员（决策 2026-08-16）；后续注册需管理员权限。
    多学员档案按 username 作为 user_id（ADR #19 双层存储）。
    """

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict:
        if not os.path.isfile(self.path):
            return {"admin": "", "users": {}}
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("users"), dict):
                return data
        except (OSError, json.JSONDecodeError):
            pass
        return {"admin": "", "users": {}}

    def load_raw(self) -> dict:
        """公开读取（server 层派生 signer 用）；返回原始结构。"""
        return self._load()

    def _save(self, data: dict) -> None:
        # 原子写：临时文件 + os.replace。直接覆盖写中途崩溃会产生半截 JSON，
        # _load 解析失败即视为空表 → 先注册者成为管理员（提权面）。
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def has_admin(self) -> bool:
        return bool(self._load().get("admin"))

    def admin_username(self) -> str:
        return self._load().get("admin", "")

    def is_admin(self, username: str) -> bool:
        return self._load().get("admin") == username

    def has_user(self, username: str) -> bool:
        """用户是否存在（v2.14：删除账号后旧 token 即刻失效的判定依据）。"""
        return (username or "").strip() in self._load().get("users", {})

    def list_users(self) -> list[dict]:
        data = self._load()
        return [
            {"username": u, "role": "admin" if u == data.get("admin") else "learner",
             "created": info.get("created", "")}
            for u, info in sorted(data.get("users", {}).items())
        ]

    def create_user(self, username: str, password: str) -> tuple[bool, str]:
        """创建用户。首个用户 = 管理员；后续创建由调用方保证管理员权限。"""
        username = (username or "").strip()
        if not _USERNAME_RE.match(username):
            return False, "用户名需 2-32 位（字母/数字/下划线/中文）"
        if username.lower() == "default":
            # "default" 是无登录档案的 uid——注册同名会与未登录数据串台（v2.14 修复）
            return False, "用户名 default 为系统保留"
        if len(password or "") < 6:
            return False, "密码至少 6 位"
        with self._lock:
            data = self._load()
            if username in data["users"]:
                return False, f"用户 {username} 已存在"
            data["users"][username] = {
                "hash": hash_password(password),
                "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "role": "admin" if not data["admin"] else "learner",
            }
            if not data["admin"]:
                data["admin"] = username  # 首个注册用户 = 管理员
            self._save(data)
            return True, username

    def register_user(self, username: str, password: str, registrar: str | None = None) -> tuple[bool, str]:
        """原子注册（v2.14）：权限检查与写入在同一把锁内，杜绝并发双管理员（TOCTOU）。

        registrar 为 None：仅当系统尚无管理员时允许（首个用户 = 管理员）；
        registrar 非 None：要求其为当前管理员，新用户角色固定 learner。
        """
        username = (username or "").strip()
        if not _USERNAME_RE.match(username):
            return False, "用户名需 2-32 位（字母/数字/下划线/中文）"
        if username.lower() == "default":
            return False, "用户名 default 为系统保留"
        if len(password or "") < 6:
            return False, "密码至少 6 位"
        with self._lock:
            data = self._load()
            if registrar is None:
                if data["admin"]:
                    return False, "系统已有管理员，注册需由管理员创建"
                role = "admin"
            else:
                if data["admin"] != registrar:
                    return False, "仅管理员可创建学员"
                role = "learner"
            if username in data["users"]:
                return False, f"用户 {username} 已存在"
            data["users"][username] = {
                "hash": hash_password(password),
                "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "role": role,
            }
            if role == "admin":
                data["admin"] = username  # 首个注册用户 = 管理员
            self._save(data)
            return True, username

    def verify(self, username: str, password: str) -> bool:
        data = self._load()
        info = data.get("users", {}).get((username or "").strip())
        if not info:
            return False
        return verify_password_hash(password or "", info.get("hash", ""))

    def set_password(self, username: str, new_password: str) -> tuple[bool, str]:
        if len(new_password or "") < 6:
            return False, "密码至少 6 位"
        with self._lock:
            data = self._load()
            if username not in data["users"]:
                return False, f"用户 {username} 不存在"
            data["users"][username]["hash"] = hash_password(new_password)
            self._save(data)
            return True, username

    def delete_user(self, username: str) -> tuple[bool, str]:
        """删除账号（仅 auth_users.json 条目，不动学情档案；purge 由调用方另行处理）。

        拒绝删除管理员：管理员账号是系统锚点，删了会失去全部管理入口。
        """
        username = (username or "").strip()
        with self._lock:
            data = self._load()
            if username == data.get("admin"):
                return False, "不能删除管理员账号"
            if username not in data["users"]:
                return False, f"用户 {username} 不存在"
            del data["users"][username]
            self._save(data)
            return True, username
