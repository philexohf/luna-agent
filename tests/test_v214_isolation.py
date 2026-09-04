"""v2.14 多账户隔离回归测试 — 审计/计量按用户隔离、注册原子化、审批响应者校验、run 超时钳制。

修复背景（2026-08-16 审核）：
  - 审计日志写入恒为 "default" 且查询不过滤 → 学员间互相可见工具参数
  - 计量汇总不按 user 过滤 → 学员可见全局 token 用量
  - auth_users.json 非原子写 + 注册 TOCTOU → 损坏/并发时管理员失守
  - /api/confirm /api/answer 不校验响应者身份 → 他人可代为批准
  - run 工具 timeout 无上限 → 模型可挂住 worker 线程
"""

import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.teaching.tools as tools_mod  # noqa: E402
import luna_agent.server as server_mod  # noqa: E402
from luna_agent.engine.audit import AuditLogger  # noqa: E402
from luna_agent.teaching.user_store import UserStore  # noqa: E402
from luna_agent.engine.meter import Meter, UsageRecord  # noqa: E402


# ── 审计：写入归属实例用户 + 查询按用户隔离 ────────────────────────────


def test_audit_record_defaults_to_instance_user(tmp_path):
    audit = AuditLogger(str(tmp_path / "meter.db"), user_id="alice")
    audit.record("tool_done", "read")
    # v2.26 评审方案 B：工具记录改消费 TOOL_DONE 事件（post_tool_hook 已移除）
    from luna_agent.engine.events import Event, EventBus, EventType

    bus = EventBus()
    audit.subscribe(bus)
    bus.emit(Event(EventType.TOOL_DONE, {"id": "c", "name": "run", "args": "{}", "result": "ok", "status": "success"}))
    items = audit.query()
    assert len(items) == 2
    assert all(i["user_id"] == "alice" for i in items)


def test_audit_query_isolated_per_user(tmp_path):
    db = str(tmp_path / "meter.db")
    AuditLogger(db, user_id="alice").record("tool_done", "read-alice")
    AuditLogger(db, user_id="bob").record("tool_done", "read-bob")
    alice = AuditLogger(db, user_id="alice")
    bob = AuditLogger(db, user_id="bob")
    assert {i["target"] for i in alice.query(user_id="alice")} == {"read-alice"}
    assert {i["target"] for i in bob.query(user_id="bob")} == {"read-bob"}
    # None = 管理员全量视图（不传 user_id 也沿用旧行为）
    assert len(alice.query(user_id=None)) == 2


# ── 计量：汇总与今日按用户隔离 ──────────────────────────────────────────


def test_meter_summary_isolated_per_user(tmp_path):
    meter = Meter(str(tmp_path / "meter.db"))
    meter.record(UsageRecord("deepseek", "m", "chat", 100, 50, 150), user_id="alice")
    meter.record(UsageRecord("deepseek", "m", "chat", 10, 5, 15), user_id="bob")
    assert meter.summary(user_id="alice")["total_tokens"] == 150
    assert meter.summary(user_id="bob")["total_tokens"] == 15
    assert meter.summary(user_id=None)["total_tokens"] == 165  # 管理员全量
    assert meter.today(user_id="alice")["total_tokens"] == 150
    assert meter.today(user_id="bob")["total_tokens"] == 15


# ── 注册原子化：锁内权限判定，杜绝并发双管理员 ──────────────────────────


def _store(tmp_path):
    return UserStore(str(tmp_path / "auth_users.json"))


def test_register_user_first_is_admin(tmp_path):
    s = _store(tmp_path)
    ok, msg = s.register_user("admin1", "pass123456", registrar=None)
    assert ok
    assert s.is_admin("admin1")
    assert s.load_raw()["users"]["admin1"]["role"] == "admin"


def test_register_user_public_blocked_once_admin_exists(tmp_path):
    s = _store(tmp_path)
    s.register_user("admin1", "pass123456", registrar=None)
    ok, msg = s.register_user("intruder", "pass123456", registrar=None)
    assert not ok and "已有管理员" in msg
    assert not s.has_user("intruder")


def test_register_user_requires_admin_registrar(tmp_path):
    s = _store(tmp_path)
    s.register_user("admin1", "pass123456", registrar=None)
    assert s.register_user("learner1", "pass123456", registrar="admin1")[0]
    ok, msg = s.register_user("learner2", "pass123456", registrar="learner1")
    assert not ok and "仅管理员" in msg
    assert not s.has_user("learner2")
    assert s.load_raw()["users"]["learner1"]["role"] == "learner"


def test_save_atomic_no_tmp_residue(tmp_path):
    s = _store(tmp_path)
    s.register_user("admin1", "pass123456", registrar=None)
    assert not (tmp_path / "auth_users.json.tmp").exists()


# ── 审批/提问响应者身份校验 ─────────────────────────────────────────────


def test_confirm_rejects_other_user(monkeypatch):
    ev = threading.Event()
    server_mod._pending_confirms["c1"] = {"event": ev, "allow": False, "group": "", "user": "alice"}
    monkeypatch.setattr(server_mod, "_request_user", Mock(get=lambda: "bob"))
    try:
        resp = server_mod.confirm_decision(server_mod.ConfirmRequest(id="c1", allow=True))
        assert resp.status_code == 403
        assert not ev.is_set()  # 未被解锁，审批仍阻塞
        assert server_mod._pending_confirms["c1"]["allow"] is False
    finally:
        server_mod._pending_confirms.pop("c1", None)


def test_confirm_allows_owner(monkeypatch):
    ev = threading.Event()
    server_mod._pending_confirms["c1"] = {"event": ev, "allow": False, "group": "", "user": "alice"}
    monkeypatch.setattr(server_mod, "_request_user", Mock(get=lambda: "alice"))
    try:
        resp = server_mod.confirm_decision(server_mod.ConfirmRequest(id="c1", allow=True))
        assert resp["ok"] is True and ev.is_set()
        assert server_mod._pending_confirms["c1"]["allow"] is True
    finally:
        server_mod._pending_confirms.pop("c1", None)


def test_answer_rejects_other_user(monkeypatch):
    ev = threading.Event()
    server_mod._pending_asks["a1"] = {"event": ev, "answer": None, "skipped": False, "group": "", "user": "alice"}
    monkeypatch.setattr(server_mod, "_request_user", Mock(get=lambda: "bob"))
    try:
        resp = server_mod.submit_answer(server_mod.AnswerRequest(id="a1", answer="B"))
        assert resp.status_code == 403
        assert not ev.is_set()
        assert server_mod._pending_asks["a1"]["answer"] is None
    finally:
        server_mod._pending_asks.pop("a1", None)


def test_answer_allows_owner(monkeypatch):
    ev = threading.Event()
    server_mod._pending_asks["a1"] = {"event": ev, "answer": None, "skipped": False, "group": "", "user": "alice"}
    monkeypatch.setattr(server_mod, "_request_user", Mock(get=lambda: "alice"))
    try:
        resp = server_mod.submit_answer(server_mod.AnswerRequest(id="a1", answer="B"))
        assert resp["ok"] is True and ev.is_set()
        assert server_mod._pending_asks["a1"]["answer"] == "B"
    finally:
        server_mod._pending_asks.pop("a1", None)


# ── run 工具 timeout 上限钳制 ───────────────────────────────────────────


def test_run_timeout_clamped_to_upper_bound(tmp_path, monkeypatch):
    # Phase B P3（2026-08-19）：run 实现已迁 engine/tools.py——monkeypatch 须打实现层
    import luna_agent.engine.tools as engine_tools_mod

    # 注入恒 allow 的策略：默认 SafetyPolicy 会把 echo 判为 ask，审批分支提前返回
    policy = Mock()
    policy.classify_command.return_value = "allow"
    tools = {t.name: t for t in tools_mod.make_tools(str(tmp_path), policy=policy)}
    captured = {}

    def fake_run(cmd, cwd, timeout=10, policy=None, approved=False, memory_limit_mb=None):
        captured["timeout"] = timeout
        return SimpleNamespace(ok=True, output="ok", error="")

    monkeypatch.setattr(engine_tools_mod, "run_command", fake_run)
    tools["run"].handler({"command": "echo hi", "timeout": 99999})
    assert captured["timeout"] == 300
    tools["run"].handler({"command": "echo hi", "timeout": 1})
    assert captured["timeout"] == 1
    tools["run"].handler({"command": "echo hi"})
    assert captured["timeout"] == 10
