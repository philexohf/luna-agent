"""审计日志测试 — 落库 / hooks 判定 / 事件订阅 / 查询过滤 / 自动清理。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.engine.audit import AuditLogger
from luna_agent.engine.db import open_db
from luna_agent.engine.events import Event, EventBus, EventType


def test_record_inserts_row(tmp_path):
    db = tmp_path / "meter.db"
    AuditLogger(str(db)).record("tool_done", "read", detail={"args": "{}", "result": "ok"}, user_id="u1")
    with open_db(db) as conn:
        row = conn.execute("SELECT user_id, event_type, target, outcome, detail FROM audit_log").fetchone()
    assert row[0] == "u1"
    assert row[1] == "tool_done"
    assert row[2] == "read"
    assert row[3] == "ok"
    assert "ok" in row[4]


def test_post_tool_hook_outcome_detection(tmp_path):
    """v2.26 评审方案 B：审计消费 TOOL_DONE 的 status（权威判定），失败/interrupted/ok 三态。"""
    bus = EventBus()
    audit = AuditLogger(str(tmp_path / "meter.db"))
    audit.subscribe(bus)
    bus.emit(Event(EventType.TOOL_DONE, {"id": "c0", "name": "run", "args": "{}", "result": "[run-failed] 命令执行失败", "status": "failed"}))
    bus.emit(Event(EventType.TOOL_DONE, {"id": "c1", "name": "read", "args": "{}", "result": "文件内容", "status": "success"}))
    bus.emit(Event(EventType.TOOL_DONE, {"id": "c2", "name": "read", "args": "{}", "result": "", "status": "interrupted"}))
    items = audit.query()
    assert {i["outcome"] for i in items} == {"ok", "failed", "interrupted"}


def test_audit_failed_covers_all_markers(tmp_path):
    """v2.26 评审（P1）：安全拦截类失败必须记 failed——doom-loop/路径越出/受保护/参数校验等。"""
    from luna_agent.engine.tools import FAILED_MARKERS, is_failed_result

    # 单一事实来源清单完整（评审要求 11 条）
    assert len(FAILED_MARKERS) == 11
    for marker in ("[doom-loop]", "路径越出", "该路径位于受保护区域", "参数校验失败", "用户拒绝了命令审批"):
        assert marker in FAILED_MARKERS, f"缺失标记: {marker}"
    # 各类拦截文本（agent._execute_tool 实际返回）都应判 failed
    for sample in (
        "[doom-loop] 已连续 3 次以相同参数调用 run",
        "路径越出项目根目录: ../x",
        "该路径位于受保护区域，禁止修改: engine/agent.py",
        "参数校验失败: path 必填",
        "用户拒绝了命令审批: del",
        "[run-failed] 命令执行失败",
    ):
        assert is_failed_result(sample), f"未识别失败: {sample}"
    # 正常结果不误判
    assert is_failed_result("文件内容") is False


def test_subscribe_records_bus_events(tmp_path):
    bus = EventBus()
    audit = AuditLogger(str(tmp_path / "meter.db"))
    audit.subscribe(bus)
    bus.emit(Event(EventType.PHASE_CHANGE, {"from": "plan", "to": "execute"}))
    bus.emit(Event(EventType.TOOL_VETO, {"name": "run", "arguments": {"cmd": "rm -rf"}, "reason": "危险命令"}))
    bus.emit(Event(EventType.ERROR, {"source": "chat", "message": "LLM 超时"}))
    items = audit.query()
    assert len(items) == 3
    assert {i["event_type"] for i in items} == {"phase_change", "tool_start", "error"}
    veto = next(i for i in items if i["event_type"] == "tool_start")
    assert veto["outcome"] == "veto"
    assert "危险命令" in veto["detail"]["reason"]


def test_query_filters_event_type_and_limit(tmp_path):
    db = tmp_path / "meter.db"
    audit = AuditLogger(str(db))
    for _ in range(5):
        audit.record("tool_done", "read")
    audit.record("phase_change", "execute")
    items = audit.query(event_type="tool_done", limit=3)
    assert len(items) == 3
    assert all(i["event_type"] == "tool_done" for i in items)


def test_auto_clean_old_rows(tmp_path):
    db = tmp_path / "meter.db"
    audit = AuditLogger(str(db), keep_days=7)
    with open_db(db) as conn:
        conn.execute(
            "INSERT INTO audit_log (ts, user_id, event_type, target, outcome, detail)"
            " VALUES ('2020-01-01T00:00:00', 'default', 'tool_done', 'old', 'ok', '{}')"
        )
        conn.commit()
    audit.record("tool_done", "new")
    items = audit.query(days=3650)
    assert all(i["target"] != "old" for i in items)


def test_disabled_logger_records_nothing(tmp_path):
    db = tmp_path / "meter.db"
    audit = AuditLogger(str(db), enabled=False)
    audit.record("tool_done", "read")
    assert audit.query() == []


class _FakeSM:
    def can_transit(self, target):
        return True

    def transit(self, target, reason=""):
        return target


class _FakeLogger:
    def warning(self, *a, **k):
        pass

    def error(self, *a, **k):
        pass

    def info(self, *a, **k):
        pass


def _stub_agent(tool_name, handler):
    """构造最小 TeachingAgent 存根，只跑 _execute_tool 的事件发射路径。"""
    from collections import deque

    from luna_agent.teaching.agent import TeachingAgent

    agent = TeachingAgent.__new__(TeachingAgent)
    agent.events = EventBus()
    agent.state_machine = _FakeSM()
    agent.logger = _FakeLogger()
    agent.tracer = type("T", (), {"append": lambda *a, **k: None})()
    agent.interactive_confirm = False
    agent.approve_commands = False
    agent.phase = "execute"
    agent._rag_enabled = False
    agent._tool_hooks_pre = {}
    agent._tool_hooks_post = {}
    agent.doom_loop_threshold = 0  # 审计测试关闭 doom-loop，专注事件发射
    agent._tool_call_history = deque(maxlen=10)
    agent.tool_map = {
        tool_name: type("Tool", (), {
            "validate": lambda self, args: None,
            "handler": staticmethod(handler),
        })(),
    }
    return agent


def test_execute_tool_emits_confirm_required():
    """审批确认点必须发射 CONFIRM_REQUIRED（审计订阅此事件）。"""
    agent = _stub_agent("write", lambda args: "已写入")
    agent.interactive_confirm = True
    got = []
    agent.events.on(EventType.CONFIRM_REQUIRED.value, got.append)
    result = agent._execute_tool("write", {"path": "a.md"})
    assert result == "已写入"
    assert len(got) == 1
    assert got[0].data["tool"] == "write"


def test_execute_tool_emits_error_on_exception():
    """工具异常路径（handler 抛错提前 return）必须发射 ERROR（审计补缺口）。"""
    def boom(args):
        raise ValueError("路径非法")

    agent = _stub_agent("read", boom)
    got = []
    agent.events.on(EventType.ERROR.value, got.append)
    result = agent._execute_tool("read", {"path": "x"})
    assert result.startswith("参数错误")
    assert len(got) == 1
    assert got[0].data["source"] == "read"
    assert "路径非法" in got[0].data["message"]
