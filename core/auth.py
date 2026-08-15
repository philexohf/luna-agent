"""认证与安全基础设施 — 密码登录 + HMAC 签名 token + 速率限制（纯 stdlib，零依赖）。

设计（对齐商业自托管工具的最低闭环）：
  - TokenSigner：token = base64(payload).签名，HMAC-SHA256 以密码派生密钥签名。
    密码变更即全部旧 token 失效；token 带过期时间（TTL 可配）。
  - check_password：secrets.compare_digest 恒定时间比较，防时序侧信道。
  - RateLimiter：内存滑动窗口（每 key 每分钟 N 次），单进程部署够用；
    多实例部署时换 Redis（接口不变）。
  - resolve_auth_mode：三态解析——auto（有密码则启用，无则禁用+警告）
    / true（强制，无密码 fail-fast 拒绝启动）/ false（显式关闭）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time

_USERNAME_RE = re.compile(r"^[\w\u4e00-\u9fff-]{2,32}$")


def check_password(provided: str, expected: str) -> bool:
    """恒定时间比较（防时序攻击）。"""
    return hmac.compare_digest(
        (provided or "").encode("utf-8"), (expected or "").encode("utf-8")
    )


# PBKDF2 密码哈希（对齐 CLI 工具哲学：哈希文件落盘，明文不落盘）。
# 格式: pbkdf2$<iterations>$<salt_b64>$<digest_b64>，verify 恒定时间比较。
_PBKDF2_ITERATIONS = 100_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", (password or "").encode("utf-8"), salt, _PBKDF2_ITERATIONS
    )
    return "pbkdf2${}${}${}".format(
        _PBKDF2_ITERATIONS,
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(digest).decode("ascii"),
    )


def verify_password_hash(password: str, stored: str) -> bool:
    try:
        algo, iterations_s, salt_b64, digest_b64 = stored.split("$")
        if algo != "pbkdf2":
            return False
        salt = base64.urlsafe_b64decode(salt_b64.encode("ascii"))
        expected = base64.urlsafe_b64decode(digest_b64.encode("ascii"))
    except (ValueError, UnicodeDecodeError):
        return False
    try:
        iterations = int(iterations_s)
    except ValueError:
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256", (password or "").encode("utf-8"), salt, iterations
    )
    return hmac.compare_digest(digest, expected)


# token 签名密钥派生：PBKDF2 慢 KDF（10 万次迭代）。
# 单次 SHA256 派生在 token 被捕获后可被 GPU 高速离线爆破弱密码；
# PBKDF2 把每次猜测成本放大 10 万倍。盐固定为应用常量（非每实例随机），
# 保证同一密码重启后旧 token 仍可验签（否则每次重启全部登录失效）。
_TOKEN_KEY_SALT = b"luna-agent-token-key-v1"
_TOKEN_KEY_ITERATIONS = 100_000


class TokenSigner:
    """HMAC 签名 token：payload（exp + uid）+ 签名，密钥由密码 PBKDF2 派生。"""

    def __init__(self, secret: str):
        self._key = hashlib.pbkdf2_hmac(
            "sha256",
            (secret or "").encode("utf-8"),
            _TOKEN_KEY_SALT,
            _TOKEN_KEY_ITERATIONS,
        )

    def issue(self, ttl_seconds: int, user_id: str = "default") -> str:
        exp = int(time.time()) + int(ttl_seconds)
        payload = f"exp={exp};uid={user_id}".encode("utf-8")
        sig = hmac.new(self._key, payload, hashlib.sha256).hexdigest()
        return base64.urlsafe_b64encode(payload).decode("ascii") + "." + sig

    def _parse(self, token: str) -> tuple[int, str] | None:
        """验签并解析 (exp, uid)；非法/过期返回 None。"""
        if not token or "." not in token:
            return None
        try:
            payload_b64, sig = token.rsplit(".", 1)
            payload = base64.urlsafe_b64decode(payload_b64.encode("ascii"))
        except (ValueError, UnicodeDecodeError):
            return None
        expected = hmac.new(self._key, payload, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return None
        text = payload.decode("utf-8", errors="replace")
        parts = dict(
            kv.split("=", 1) for kv in text.split(";") if "=" in kv
        )
        if "exp" not in parts:
            return None
        try:
            exp = int(parts["exp"])
        except ValueError:
            return None
        if exp <= time.time():
            return None
        return exp, parts.get("uid", "default")

    def verify(self, token: str) -> bool:
        return self._parse(token) is not None

    def verify_user(self, token: str) -> str | None:
        """验签并返回 user_id（非法/过期返回 None）。"""
        parsed = self._parse(token)
        return parsed[1] if parsed else None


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


class RateLimiter:
    """内存滑动窗口限流：每 key 每 60 秒最多 per_minute 次。"""

    def __init__(self, per_minute: int):
        self.per_minute = int(per_minute)
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        if self.per_minute <= 0:
            return True
        with self._lock:
            now = time.monotonic()
            hits = [t for t in self._hits.get(key, []) if now - t < 60]
            if len(hits) >= self.per_minute:
                self._hits[key] = hits
                return False
            hits.append(now)
            self._hits[key] = hits
            if len(self._hits) > 1000:  # 防 key 无限增长
                # 只剔除已过期（>60s 无新请求）的 key——全量 clear() 会把正常用户的
                # 限流记录一并清掉：攻击者用大量伪造来源 IP 撑破阈值即可触发全清、
                # 让所有人的限流记录归零实现绕过。
                stale = [k for k, v in self._hits.items() if not v or now - v[-1] >= 60]
                for k in stale:
                    self._hits.pop(k, None)
            return True


class AuthModeError(ValueError):
    """认证配置非法（如 enabled=true 但未设密码）。"""


def resolve_auth_mode(enabled, password: str | None) -> str:
    """三态解析 → enabled / disabled。enabled=true 无密码时抛 AuthModeError（fail-fast）。"""
    password = (password or "").strip()
    if enabled is True or enabled == "true":
        if not password:
            raise AuthModeError(
                "auth.enabled=true 但未设置环境变量 LUNA_AGENT_PASSWORD——"
                "强制认证模式下拒绝无密码启动（不做静默回退）。"
            )
        return "enabled"
    if enabled in (None, "auto"):
        return "enabled" if password else "disabled"
    return "disabled"  # false / "false"
