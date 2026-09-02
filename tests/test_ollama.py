"""本地 Ollama 支持测试（v2.28）：开关过滤 / 启用出现 / 关闭全量回退 / API 直切拦截 / 管理员门禁。

评审补强（2026-09-01）：
- POST /api/model 不得绕过开关直切 ollama（悬空态闭环）
- POST /api/ollama 仅管理员可开关（对齐 set_model/set_api_key 门禁）
- 关闭时所有选中 ollama 的用户 agent 一并回退（不只操作者自身）
"""

import io
import json
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.server as server_mod  # noqa: E402
from luna_agent.engine.llm import Route, _PRESET_MODELS  # noqa: E402


def _fake_agent(provider: str = "deepseek", model: str = "deepseek-chat", rag: bool = False):
    """构造带指定 route 的假 agent（llm.config.resolve_route 是 key 接口）。"""
    fake = Mock()
    route = Route(
        id=provider,
        base_url=f"http://{provider}.local/v1",
        model=model,
        api_key_env=f"{provider.upper()}_API_KEY",
        context_tokens=16384,
        api_key_optional=(provider == "ollama"),
    )
    fake.llm.config.resolve_route.return_value = route
    fake.llm.config.effective_api_key.return_value = ""
    fake.project_root = "/tmp/proj"
    fake.phase = "concept"
    fake.style = "luna"
    fake.rag_enabled = rag
    return fake


def _patch_state(monkeypatch, agents=None, overrides=None, enabled=False):
    """重置 server 全局态：agent 池 / 覆盖 / ollama 开关 / Key 存储。"""
    monkeypatch.setattr(server_mod, "_agents", agents or {})
    monkeypatch.setattr(server_mod, "_base_overrides", overrides or {})
    monkeypatch.setattr(server_mod, "_ollama_enabled", enabled)
    monkeypatch.setattr(server_mod, "load_saved_api_keys", lambda: {})


def _ollama_provider_ids(resp: dict) -> list[str]:
    return [p["id"] for p in resp["llm"]["providers"]]


def test_settings_hides_ollama_when_disabled(monkeypatch):
    """默认关闭：ollama 不出现在 provider 目录，开关态为 False。"""
    _patch_state(monkeypatch, enabled=False)
    monkeypatch.setattr(server_mod, "get_agent", lambda: _fake_agent())
    resp = server_mod.settings()
    assert resp["llm"]["ollama_enabled"] is False
    assert "ollama" not in _ollama_provider_ids(resp)


def test_enable_ollama_lists_provider_with_key(monkeypatch):
    """开启后：ollama 出现在目录且免 Key provider 视为已配置（has_api_key=True）。"""
    _patch_state(monkeypatch, enabled=False)
    monkeypatch.setattr(server_mod, "get_agent", lambda: _fake_agent())
    resp = server_mod.set_ollama(server_mod.OllamaRequest(enabled=True))
    assert resp == {"ok": True, "ollama_enabled": True}
    assert server_mod._ollama_enabled is True
    resp = server_mod.settings()
    assert "ollama" in _ollama_provider_ids(resp)
    ollama = next(p for p in resp["llm"]["providers"] if p["id"] == "ollama")
    assert ollama["has_api_key"] is True


def test_disable_ollama_falls_back_all_users(monkeypatch):
    """关闭时：所有选中 ollama 的 agent 回退默认 provider，未选中者不动；清 model 覆盖、继承 RAG。"""
    alice_agent = _fake_agent("ollama", "qwen3:8b", rag=True)
    bob_agent = _fake_agent("deepseek")
    _patch_state(
        monkeypatch,
        agents={"alice": alice_agent, "bob": bob_agent},
        overrides={"llm": {"provider": "ollama", "model": "qwen3:8b"}},
        enabled=True,
    )
    built = {}

    def fake_build(**kw):
        ag = _fake_agent("deepseek")
        ag._built_user_id = kw.get("user_id")
        built[kw.get("user_id")] = ag
        return ag

    monkeypatch.setattr(server_mod, "_build_agent", fake_build)
    resp = server_mod.set_ollama(server_mod.OllamaRequest(enabled=False))
    assert resp == {"ok": True, "ollama_enabled": False}
    # 覆盖回退到 config 默认 provider，model 覆盖被清除（ollama 模型名不泄漏）
    assert server_mod._base_overrides["llm"]["provider"] == "deepseek"
    assert "model" not in server_mod._base_overrides["llm"]
    # 选中 ollama 的 alice 被重建回退；bob 不受影响
    assert "alice" in built and server_mod._agents["alice"] is built["alice"]
    assert built["alice"]._built_user_id == "alice"
    assert server_mod._agents["bob"] is bob_agent
    # RAG 状态继承（v2.16 语义）
    built["alice"].enable_rag.assert_called_once_with(True)


def test_disable_ollama_no_victims_no_rebuild(monkeypatch):
    """关闭时无人选中 ollama：不重建任何 agent，仅回退覆盖。"""
    bob_agent = _fake_agent("deepseek")
    _patch_state(
        monkeypatch,
        agents={"bob": bob_agent},
        overrides={"llm": {"provider": "deepseek", "model": "deepseek-v4-flash"}},
        enabled=True,
    )
    monkeypatch.setattr(server_mod, "_build_agent", Mock(side_effect=AssertionError("不应重建")))
    resp = server_mod.set_ollama(server_mod.OllamaRequest(enabled=False))
    assert resp["ok"] is True
    assert server_mod._agents["bob"] is bob_agent
    assert server_mod._base_overrides["llm"]["provider"] == "deepseek"
    assert "model" not in server_mod._base_overrides["llm"]


def test_model_switch_to_ollama_blocked_when_disabled(monkeypatch):
    """未启用时 API 直切 ollama 被拒（400）——防「选中却被隐藏」悬空态旁路。"""
    _patch_state(monkeypatch, enabled=False)
    resp = server_mod.set_model(server_mod.ModelRequest(provider="ollama"))
    assert resp.status_code == 400
    assert "ollama" in resp.body.decode().lower()


def test_model_switch_to_ollama_allowed_when_enabled(monkeypatch):
    """启用后 API 直切 ollama 正常放行，agent 池按当前用户替换。"""
    old = _fake_agent()
    new = _fake_agent("ollama", "qwen3:8b")
    _patch_state(monkeypatch, enabled=True)
    monkeypatch.setattr(server_mod, "get_agent", lambda: old)
    monkeypatch.setattr(server_mod, "_build_agent", lambda **kw: new)
    resp = server_mod.set_model(server_mod.ModelRequest(provider="ollama"))
    assert resp["ok"] is True
    assert resp["provider"] == "ollama"
    assert server_mod._agents["default"] is new


def test_ollama_switch_requires_admin(monkeypatch):
    """多学员模式（认证开启 + 已设管理员）下，学员开关 ollama 被拒（403）。"""
    _patch_state(monkeypatch, enabled=False)
    monkeypatch.setattr(server_mod, "_auth_mode", "enabled")
    user_store = Mock()
    user_store.has_admin.return_value = True
    user_store.is_admin.return_value = False
    monkeypatch.setattr(server_mod, "_user_store", user_store)
    resp = server_mod.set_ollama(server_mod.OllamaRequest(enabled=True))
    assert resp.status_code == 403
    assert server_mod._ollama_enabled is False  # 被拒后开关未变


def test_ollama_switch_allowed_for_admin(monkeypatch):
    """多学员模式下管理员开关 ollama 正常放行。"""
    _patch_state(monkeypatch, enabled=False)
    monkeypatch.setattr(server_mod, "_auth_mode", "enabled")
    user_store = Mock()
    user_store.has_admin.return_value = True
    user_store.is_admin.return_value = True
    monkeypatch.setattr(server_mod, "_user_store", user_store)
    resp = server_mod.set_ollama(server_mod.OllamaRequest(enabled=True))
    assert resp == {"ok": True, "ollama_enabled": True}


class _FakeOllamaResp:
    """模拟 ollama /api/tags 响应（context manager + json.load 可读）。"""

    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return io.StringIO(json.dumps(self._payload))

    def __exit__(self, *exc):
        return False


def _reset_ollama_models_state(monkeypatch):
    monkeypatch.setattr(server_mod, "_ollama_models_cache", [])
    monkeypatch.setattr(server_mod, "_ollama_models_cache_at", 0.0)


def test_ollama_models_enumerate_from_tags(monkeypatch):
    """本地 /api/tags 返回的模型列表枚举为 (name, name)，空 name 跳过。"""
    _reset_ollama_models_state(monkeypatch)
    payload = {"models": [{"name": "qwen3:8b"}, {"name": "qwen3:14b"}, {"name": ""}]}
    monkeypatch.setattr(server_mod, "urlopen", lambda url, timeout: _FakeOllamaResp(payload))
    assert server_mod._ollama_installed_models() == (
        ("qwen3:8b", "qwen3:8b"),
        ("qwen3:14b", "qwen3:14b"),
    )


def test_ollama_models_fallback_when_service_down(monkeypatch):
    """ollama 服务不可达（未启动/超时）→ 回退预设 qwen3:8b，不阻断 settings。"""
    _reset_ollama_models_state(monkeypatch)

    def boom(*a, **k):
        raise OSError("connect refused")

    monkeypatch.setattr(server_mod, "urlopen", boom)
    assert server_mod._ollama_installed_models() == _PRESET_MODELS["ollama"]


def test_ollama_models_cached_within_ttl(monkeypatch):
    """TTL 30s 内重复枚举不重复请求本地服务。"""
    _reset_ollama_models_state(monkeypatch)
    calls = {"n": 0}

    def fake_urlopen(url, timeout):
        calls["n"] += 1
        return _FakeOllamaResp({"models": [{"name": "qwen3:8b"}]})

    monkeypatch.setattr(server_mod, "urlopen", fake_urlopen)
    assert server_mod._ollama_installed_models() == (("qwen3:8b", "qwen3:8b"),)
    assert server_mod._ollama_installed_models() == (("qwen3:8b", "qwen3:8b"),)
    assert calls["n"] == 1  # 缓存命中，未再次探测


def test_ollama_models_dynamic_in_settings(monkeypatch):
    """开启后 settings 的 ollama.models 为动态枚举结果——前端模型菜单直接多选。"""
    _patch_state(monkeypatch, enabled=True)
    monkeypatch.setattr(server_mod, "get_agent", lambda: _fake_agent())
    monkeypatch.setattr(
        server_mod,
        "_ollama_installed_models",
        lambda: (("qwen3:8b", "qwen3:8b"), ("qwen3:14b", "qwen3:14b")),
    )
    resp = server_mod.settings()
    ollama = next(p for p in resp["llm"]["providers"] if p["id"] == "ollama")
    assert [m["id"] for m in ollama["models"]] == ["qwen3:8b", "qwen3:14b"]


def test_enable_ollama_clears_models_cache(monkeypatch):
    """开启开关时清空模型枚举缓存——立即重新枚举，不吃旧缓存。"""
    _patch_state(monkeypatch, enabled=False)
    monkeypatch.setattr(server_mod, "_ollama_models_cache", [("old:model", "old:model")])
    monkeypatch.setattr(server_mod, "_ollama_models_cache_at", time.monotonic())
    resp = server_mod.set_ollama(server_mod.OllamaRequest(enabled=True))
    assert resp == {"ok": True, "ollama_enabled": True}
    assert server_mod._ollama_models_cache == []
    assert server_mod._ollama_models_cache_at == 0.0


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
