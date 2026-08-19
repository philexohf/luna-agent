"""主循环守卫测试 — doom-loop 检测 / 级联拒绝 / 参数校验引导文案（对齐 OpenCode）。"""

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.server as server_mod  # noqa: E402
from luna_agent.teaching.agent import TeachingAgent  # noqa: E402
from luna_agent.engine.events import EventBus, EventType  # noqa: E402
from luna_agent.teaching.tools import Tool  # noqa: E402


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

    def debug(self, *a, **k):
        pass


def _stub_agent(tool_name, handler, parameters=None, threshold=3):
    """最小 TeachingAgent 存根，只跑 _execute_tool 的守卫路径。"""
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
    agent.doom_loop_threshold = threshold
    agent._tool_call_history = __import__("collections").deque(maxlen=10)
    agent.tool_map = {
        tool_name: Tool(
            name=tool_name, description="d",
            parameters=parameters or {"path": {"type": "string"}},
            handler=handler,
        ),
    }
    return agent


class TestDoomLoop:
    def test_third_identical_call_vetoed(self):
        """连续 3 次同工具同参数 → 第 3 次跳过执行，返回引导性提示。"""
        calls = []

        def handler(args):
            calls.append(args)
            return "ok"

        agent = _stub_agent("read", handler)
        vetos = []
        agent.events.on(EventType.TOOL_VETO.value, vetos.append)
        for _ in range(2):
            assert agent._execute_tool("read", {"path": "a.py"}) == "ok"
        result = agent._execute_tool("read", {"path": "a.py"})
        assert "[doom-loop]" in result
        assert "停止重复调用" in result
        assert len(calls) == 2  # handler 只执行了 2 次
        assert len(vetos) == 1
        assert vetos[0].data["name"] == "read"

    def test_threshold_zero_disables(self):
        calls = []

        agent = _stub_agent("read", lambda args: calls.append(args) or "ok", threshold=0)
        for _ in range(5):
            assert agent._execute_tool("read", {"path": "a.py"}) == "ok"
        assert len(calls) == 5

    def test_different_args_reset(self):
        """A,A,B,A：不同参数打破连续性，不触发 veto。"""
        calls = []
        agent = _stub_agent("read", lambda args: calls.append(args) or "ok")
        agent._execute_tool("read", {"path": "a.py"})
        agent._execute_tool("read", {"path": "a.py"})
        agent._execute_tool("read", {"path": "b.py"})
        assert agent._execute_tool("read", {"path": "a.py"}) == "ok"
        assert len(calls) == 4


class TestValidateMessages:
    def test_missing_required_has_guidance(self):
        t = Tool(name="read", description="d",
                 parameters={"path": {"type": "string"}, "line_range": {"type": "string", "optional": True}},
                 handler=lambda a: "ok")
        err = t.validate({})
        assert "缺少必填参数: path" in err
        assert "可选参数" in err
        assert "重试" in err

    def test_type_mismatch_has_guidance(self):
        t = Tool(name="read", description="d", parameters={"path": {"type": "string"}}, handler=lambda a: "ok")
        err = t.validate({"path": 123})
        assert "应为 string" in err
        assert "重试" in err

    def test_validate_failure_emits_error_event(self):
        """validate 失败提前 return 不经 post hook——补 ERROR 事件关闭审计缺口。"""
        agent = _stub_agent("read", lambda args: "ok")
        errs = []
        agent.events.on(EventType.ERROR.value, errs.append)
        result = agent._execute_tool("read", {"unknown": 1})
        assert result.startswith("参数校验失败")
        assert len(errs) == 1
        assert errs[0].data["source"] == "read"


class TestCascadeReject:
    def test_reject_group_resolves_pendings(self):
        server_mod._request_groups["g"] = {"denied": False}
        e1, e2 = threading.Event(), threading.Event()
        server_mod._pending_confirms["c1"] = {"event": e1, "allow": True, "group": "g"}
        server_mod._pending_asks["a1"] = {"event": e2, "answer": "x", "skipped": False, "group": "g"}
        try:
            server_mod._reject_group("g")
            assert server_mod._request_groups["g"]["denied"] is True
            assert e1.is_set() and e2.is_set()
            assert server_mod._pending_confirms["c1"]["allow"] is False
            assert server_mod._pending_asks["a1"]["skipped"] is True
            assert server_mod._pending_asks["a1"]["answer"] is None
        finally:
            server_mod._pending_confirms.pop("c1", None)
            server_mod._pending_asks.pop("a1", None)
            server_mod._request_groups.pop("g", None)

    def test_reject_group_isolated_per_group(self):
        server_mod._request_groups["g1"] = {"denied": False}
        server_mod._request_groups["g2"] = {"denied": False}
        e = threading.Event()
        server_mod._pending_confirms["c"] = {"event": e, "allow": True, "group": "g2"}
        try:
            server_mod._reject_group("g1")
            assert not e.is_set()
            assert server_mod._request_groups["g2"]["denied"] is False
        finally:
            server_mod._pending_confirms.pop("c", None)
            server_mod._request_groups.pop("g1", None)
            server_mod._request_groups.pop("g2", None)

    def test_confirm_short_circuits_denied_group(self, monkeypatch):
        server_mod._request_groups["g"] = {"denied": True}
        server_mod._stream_tls.group_id = "g"
        try:
            assert server_mod._web_confirm("run", {"command": "del x"}) is False
        finally:
            server_mod._request_groups.pop("g", None)

    def test_ask_short_circuits_denied_group(self, monkeypatch):
        server_mod._request_groups["g"] = {"denied": True}
        server_mod._stream_tls.group_id = "g"
        try:
            assert server_mod._web_ask("问题", ["A"], False, True) == {"skipped": True}
        finally:
            server_mod._request_groups.pop("g", None)
