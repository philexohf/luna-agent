"""认证与安全基础设施测试 — core/auth.py（token 签发/验签/过期、密码时序比较、限流、三态解析）。"""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.core.auth import (  # noqa: E402
    AuthModeError,
    RateLimiter,
    TokenSigner,
    check_password,
    hash_password,
    resolve_auth_mode,
    verify_password_hash,
)


class TestPasswordHash:
    """PBKDF2 密码哈希（auth_secret.json 落盘格式）。"""

    def test_hash_and_verify(self):
        stored = hash_password("mypassword")
        assert stored.startswith("pbkdf2$")
        assert verify_password_hash("mypassword", stored) is True
        assert verify_password_hash("wrong", stored) is False

    def test_unique_salts(self):
        assert hash_password("same") != hash_password("same")

    def test_tampered_rejected(self):
        stored = hash_password("mypassword")
        parts = stored.split("$")
        parts[3] = "0" * len(parts[3])
        assert verify_password_hash("mypassword", "$".join(parts)) is False

    def test_garbage_rejected(self):
        for bad in ("", "x$y", "pbkdf2$abc$!!$!!", "notpbkdf2$1$aa$bb"):
            assert verify_password_hash("pw", bad) is False

    def test_empty_password_supported(self):
        stored = hash_password("")
        assert verify_password_hash("", stored) is True


class TestTokenSigner:
    def test_issue_and_verify(self):
        s = TokenSigner("secret-password")
        assert s.verify(s.issue(3600)) is True

    def test_tampered_token_rejected(self):
        s = TokenSigner("secret-password")
        token = s.issue(3600)
        payload, sig = token.rsplit(".", 1)
        assert s.verify(payload + "." + "0" * 64) is False
        assert s.verify(token + "x") is False

    def test_expired_token_rejected(self):
        s = TokenSigner("secret-password")
        token = s.issue(-10)  # 已过期 10 秒
        assert s.verify(token) is False

    def test_garbage_rejected(self):
        s = TokenSigner("secret-password")
        for bad in ("", "no-dot", "!!!.!!!", "a.b.c"):
            assert s.verify(bad) is False

    def test_different_password_invalidates(self):
        token = TokenSigner("old-password").issue(3600)
        assert TokenSigner("new-password").verify(token) is False


class TestCheckPassword:
    def test_correct_and_wrong(self):
        assert check_password("正确密码", "正确密码") is True
        assert check_password("错误密码", "正确密码") is False

    def test_empty_handled(self):
        assert check_password("", "") is True
        assert check_password("x", "") is False


class TestRateLimiter:
    def test_allow_under_limit(self):
        r = RateLimiter(3)
        assert all(r.allow("ip1") for _ in range(3))

    def test_deny_over_limit(self):
        r = RateLimiter(2)
        assert r.allow("ip1") and r.allow("ip1")
        assert r.allow("ip1") is False

    def test_per_key_isolation(self):
        r = RateLimiter(1)
        assert r.allow("ip1") is True
        assert r.allow("ip2") is True  # 不同 key 互不影响

    def test_disabled_when_zero(self):
        r = RateLimiter(0)
        assert all(r.allow("ip") for _ in range(100))

    def test_cleanup_removes_stale_not_active_keys(self):
        """防绕过：key 数超阈值时只清过期 key，不清活跃 key——
        全量 clear() 会让攻击者用大量伪造 IP 触发全清、归零正常用户的限流记录。"""
        r = RateLimiter(5)
        for _ in range(5):
            assert r.allow("victim") is True
        assert r.allow("victim") is False  # victim 已达配额
        for i in range(1001):  # 撑破清理阈值
            r.allow(f"attacker-{i}")
        assert r.allow("victim") is False  # 活跃记录的限流仍然生效
        assert len(r._hits) > 1  # 清理没有把一切清空


class TestResolveAuthMode:
    def test_auto_with_password(self):
        assert resolve_auth_mode("auto", "pw") == "enabled"

    def test_auto_without_password(self):
        assert resolve_auth_mode("auto", "") == "disabled"
        assert resolve_auth_mode(None, None) == "disabled"

    def test_true_requires_password(self):
        assert resolve_auth_mode(True, "pw") == "enabled"
        assert resolve_auth_mode("true", "pw") == "enabled"
        with pytest.raises(AuthModeError, match="LUNA_AGENT_PASSWORD"):
            resolve_auth_mode(True, "")
        with pytest.raises(AuthModeError):
            resolve_auth_mode("true", None)

    def test_false_disables(self):
        assert resolve_auth_mode(False, "pw") == "disabled"
        assert resolve_auth_mode("false", "pw") == "disabled"
