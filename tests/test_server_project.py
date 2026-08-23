"""项目切换回归测试 — /api/project 必须用新路径重建 agent。

事故：_build_agent 误传 old.project_root，切换项目永远不生效
（响应里 project_root 仍是旧根，前端徽章不变）。
"""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.server as server_mod  # noqa: E402


@pytest.fixture()
def fake_agents(tmp_path, monkeypatch):
    old_root = tmp_path / "old"
    new_root = tmp_path / "new"
    old_root.mkdir()
    new_root.mkdir()
    fake_old = Mock(project_root=str(old_root), phase="plan", style="luna")
    fake_new = Mock()
    fake_new.project_root = str(new_root)
    fake_new.phase = "plan"
    fake_new.style = "luna"
    fake_new.tools_enabled = True
    fake_new.rag_enabled = False
    fake_new.tools = []
    return str(new_root), fake_old, fake_new


def test_set_project_uses_new_path(tmp_path, monkeypatch, fake_agents):
    new_root, fake_old, fake_new = fake_agents
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake_old)
    captured = {}

    def fake_build(project_root, phase, style, api_key, **kw):
        captured["project_root"] = project_root
        captured["phase"] = phase
        captured["style"] = style
        return fake_new

    monkeypatch.setattr(server_mod, "_build_agent", fake_build)
    req = type("R", (), {})()
    req.path = new_root
    resp = server_mod.set_project(req)
    assert resp["ok"] is True
    assert captured["project_root"] == new_root  # 新路径，不是旧根
    assert resp["project_root"] == new_root
    assert captured["phase"] == "plan"  # 人格/阶段保留


def test_set_project_rejects_missing_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(server_mod, "get_agent", lambda: Mock(project_root="x", phase="plan", style="luna"))
    req = type("R", (), {})()
    req.path = str(tmp_path / "not-exist")
    resp = server_mod.set_project(req)
    assert resp["ok"] is False
    assert "路径不存在" in resp["error"]


class TestSetProjectPermission:
    """v2.26 评审修复（P1-1）：/api/project 补管理员门控——学员不可切项目根读敏感文件。"""

    def _req(self, path):
        req = type("R", (), {})()
        req.path = path
        return req

    def test_learner_denied_403(self, tmp_path, monkeypatch):
        """学员（非特权）→ 403，且不触发 agent 重建。"""
        built = []

        def fake_build(**kw):
            built.append(kw)
            return Mock()

        monkeypatch.setattr(server_mod, "_build_agent", fake_build)
        monkeypatch.setattr(server_mod, "_is_privileged", lambda uid: False)
        from fastapi.responses import JSONResponse

        resp = server_mod.set_project(self._req(str(tmp_path)))
        assert isinstance(resp, JSONResponse) and resp.status_code == 403
        assert built == [], "学员被拒时不得重建 agent"

    def test_default_user_allowed(self, tmp_path, monkeypatch, fake_agents):
        """default 用户（单用户模式）→ 正常切换（回归：门控不影响默认账户）。"""
        new_root, fake_old, fake_new = fake_agents
        monkeypatch.setattr(server_mod, "get_agent", lambda: fake_old)
        monkeypatch.setattr(server_mod, "_is_privileged", lambda uid: True)
        monkeypatch.setattr(server_mod, "_build_agent",
                            lambda **kw: (setattr(fake_new, "project_root", new_root) or fake_new))
        resp = server_mod.set_project(self._req(new_root))
        assert resp["ok"] is True

    def test_auth_disabled_default_privileged(self, tmp_path, monkeypatch):
        """认证关闭（uid 默认 default）→ _is_privileged 恒 True（单用户零影响）。"""
        from unittest.mock import Mock

        monkeypatch.setattr(server_mod, "get_agent", lambda: Mock(project_root="x", phase="plan", style="luna"))
        new_root = tmp_path / "n"
        new_root.mkdir()
        fake_new = Mock()
        fake_new.project_root = str(new_root)
        fake_new.phase = "plan"
        fake_new.style = "luna"
        fake_new.tools_enabled = True
        fake_new.rag_enabled = False
        fake_new.tools = []
        monkeypatch.setattr(server_mod, "_build_agent", lambda **kw: fake_new)
        assert server_mod._is_privileged(server_mod._request_user.get()) is True
        resp = server_mod.set_project(self._req(str(new_root)))
        assert resp["ok"] is True


def test_chat_history_filters_internal_messages(monkeypatch):
    """/api/history：只返回 user/assistant 可见消息，system/tool 内部消息不外泄。"""
    fake = Mock(style="luna", phase="plan")
    fake.messages = [
        {"role": "system", "content": "内部提示，不外泄"},
        {"role": "user", "content": "学生问题"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t", "function": {"name": "read"}}]},
        {"role": "tool", "content": "工具结果"},
        {"role": "assistant", "content": "导师回答"},
        {"role": "system", "content": "会话恢复提示"},
    ]
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.chat_history()
    assert resp["style"] == "luna"
    assert [(m["role"], m["content"]) for m in resp["messages"]] == [
        ("user", "学生问题"),
        ("assistant", "导师回答"),
    ]


def test_usage_today_delegates(monkeypatch):
    """BUG 修复：/api/usage?today=1 走自然日聚合（午夜归零），不再是滚动 24h 窗口。"""
    fake = Mock()
    fake.usage_today.return_value = {"day": "2026-08-14", "total_tokens": 42}
    monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
    resp = server_mod.usage_summary(days=7, today=True)
    assert resp["total_tokens"] == 42
    fake.usage_today.assert_called_once()


# ── agent 池并发（2026-08-16，ADR #19）────────────────────────────────

def _pool_test_setup(monkeypatch):
    """清空池并 mock _build_agent，返回 (结果收集列表, 调用计数)。"""
    from threading import Lock

    server_mod._agents.clear()
    built: list = []
    lock = Lock()

    def fake_build(project_root, phase, style, api_key, **kw):
        with lock:
            built.append(kw.get("user_id"))
        return Mock()

    monkeypatch.setattr(server_mod, "_build_agent", fake_build)
    return built


def test_get_agent_concurrent_single_instance(monkeypatch):
    """P1 修复：同用户并发懒建只产生一个实例（无锁版会分裂出多个、后写覆盖）。"""
    import threading

    built = _pool_test_setup(monkeypatch)
    # ContextVar 不支持 setattr 且不跨线程传播——整体替换为固定 uid 的假对象
    monkeypatch.setattr(server_mod, "_request_user", Mock(get=lambda: "alice"))
    barrier = threading.Barrier(8)
    results: list = []

    def worker():
        barrier.wait()  # 8 线程同拍起跑，最大化竞态窗口
        results.append(server_mod.get_agent())

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(server_mod._agents) == 1  # 池内仅 1 个实例
    assert all(r is results[0] for r in results)  # 所有请求拿到同一对象
    assert len(built) == 1  # _build_agent 只调一次
    assert "alice" in server_mod._agents
    server_mod._agents.clear()  # 模块级池：清理，防污染后续测试


def test_get_agent_pool_full_returns_503(monkeypatch):
    """池满（20）时返回 HTTP 503，而非 500 裸错误。"""
    from fastapi import HTTPException

    built = _pool_test_setup(monkeypatch)
    monkeypatch.setattr(server_mod, "_AGENT_POOL_MAX", 20)
    for i in range(20):
        monkeypatch.setattr(server_mod, "_request_user", Mock(get=lambda i=i: f"user{i}"))
        server_mod.get_agent()
    monkeypatch.setattr(server_mod, "_request_user", Mock(get=lambda: "user21"))
    with pytest.raises(HTTPException) as exc:
        server_mod.get_agent()
    assert exc.value.status_code == 503
    assert len(built) == 20
    server_mod._agents.clear()


# ── 删除学员端点（v2.14 多学员管理闭环）──────────────────────────────

def test_delete_user_requires_admin(monkeypatch):
    """仅管理员可删除学员；学员调用 → 403。"""
    monkeypatch.setattr(server_mod, "_user_store", Mock(is_admin=lambda u: False))
    monkeypatch.setattr(server_mod, "_request_user", Mock(get=lambda: "student"))
    resp = server_mod.delete_user("victim")
    assert resp.status_code == 403


def test_delete_user_purge_uses_package_root(monkeypatch, tmp_path):
    """P1 修复：purge 的根必须是包根（agent_root），不是学员切换过的 project_root。"""
    from pathlib import Path

    captured = {}

    def fake_purge(root, user_id):
        captured["root"] = root
        captured["user_id"] = user_id
        return {"removed": 3}

    monkeypatch.setattr(server_mod, "_user_store",
                        Mock(is_admin=lambda u: True, delete_user=lambda u: (True, u)))
    monkeypatch.setattr(server_mod, "_request_user", Mock(get=lambda: "admin"))
    # 学员曾切换项目：池中实例的 project_root 指向教学项目（旧代码会误用它）
    server_mod._agents["victim"] = Mock(project_root=str(tmp_path / "other_project"))
    monkeypatch.setattr("luna_agent.teaching.learner_store.purge_user_profile", fake_purge)
    resp = server_mod.delete_user("victim", purge=1)
    assert resp["ok"] is True
    assert captured["user_id"] == "victim"
    assert captured["root"] == str(Path(server_mod.__file__).resolve().parent)  # 包根
    assert "victim" not in server_mod._agents  # 池条目已释放
    server_mod._agents.clear()


def test_delete_user_purge_failure_reported(monkeypatch):
    """P3-2：账号已删但档案清除异常 → 如实告知（warning），不静默。"""
    import luna_agent.teaching.learner_store as ls

    def fake_purge_boom(root, user_id):
        raise OSError("disk gone")

    monkeypatch.setattr(server_mod, "_user_store",
                        Mock(is_admin=lambda u: True, delete_user=lambda u: (True, u)))
    monkeypatch.setattr(server_mod, "_request_user", Mock(get=lambda: "admin"))
    monkeypatch.setattr(ls, "purge_user_profile", fake_purge_boom)
    resp = server_mod.delete_user("victim", purge=1)
    assert resp["ok"] is True  # 账号已删
    assert "档案清除失败" in resp.get("warning", "")


def test_middleware_rejects_deleted_user_token(monkeypatch):
    """v2.14：账号删除即吊销——token 验签通过但用户已不存在 → 401（不得重建访问）。"""
    import asyncio

    from fastapi.responses import JSONResponse
    from starlette.requests import Request

    monkeypatch.setattr(server_mod, "_auth_mode", "enabled")
    monkeypatch.setattr(server_mod, "_auth_signer", Mock(verify_user=lambda t: "deleted_user"))
    monkeypatch.setattr(server_mod, "_user_store", Mock(has_user=lambda u: False))

    async def call_next(request):
        return JSONResponse({"ok": True})

    scope = {
        "type": "http", "method": "GET", "path": "/api/history",
        "headers": [(b"authorization", b"Bearer valid-sig-but-deleted")],
        "client": ("127.0.0.1", 12345), "query_string": b"", "scheme": "http",
    }
    resp = asyncio.run(server_mod.security_middleware(Request(scope), call_next))
    assert resp.status_code == 401


def test_middleware_allows_existing_user_token(monkeypatch):
    """对照：token 有效且用户仍存在 → 正常放行，uid 注入请求上下文。"""
    import asyncio

    from fastapi.responses import JSONResponse
    from starlette.requests import Request

    monkeypatch.setattr(server_mod, "_auth_mode", "enabled")
    monkeypatch.setattr(server_mod, "_auth_signer", Mock(verify_user=lambda t: "alive_user"))
    monkeypatch.setattr(server_mod, "_user_store", Mock(has_user=lambda u: True))

    async def call_next(request):
        return JSONResponse({"ok": True, "uid": server_mod._request_user.get()})

    scope = {
        "type": "http", "method": "GET", "path": "/api/history",
        "headers": [(b"authorization", b"Bearer ok")],
        "client": ("127.0.0.1", 12345), "query_string": b"", "scheme": "http",
    }
    resp = asyncio.run(server_mod.security_middleware(Request(scope), call_next))
    assert resp.status_code == 200
    import json
    assert json.loads(resp.body)["uid"] == "alive_user"
