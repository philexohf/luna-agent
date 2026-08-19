"""主循环 P0 恢复/纠正测试 — 上下文超限重试闭环 + veto 前置纠正（对齐 dsh 主循环设计）。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.teaching.agent as agent_mod  # noqa: E402
from luna_agent.teaching.tools import Tool  # noqa: E402


def _delta(**kw):
    return SimpleNamespace(**kw)


def _chunk(delta, finish_reason=None):
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)])


def _tool_call_chunk(name, args_json, idx=0):
    tc = SimpleNamespace(index=idx, id="call_1", function=SimpleNamespace(name=name, arguments=args_json))
    return _chunk(_delta(content=None, reasoning_content=None, tool_calls=[tc]))


def _text_chunk(text):
    return _chunk(_delta(content=text, reasoning_content=None, tool_calls=None))


class ScriptedLLM:
    """按脚本逐次产出 chunk 的 LLM 桩；记录每次请求的 messages 供断言。"""

    def __init__(self, script):
        self.script = script
        self.calls = 0
        self.sent: list[list[dict]] = []
        self.last_usage = None

    def chat_stream(self, messages, tools=None):
        self.sent.append(list(messages))
        i = self.calls
        self.calls += 1
        step = self.script[i]
        if isinstance(step, Exception):
            raise step
        return iter(step)


@pytest.fixture(autouse=True)
def _isolate_agent_root(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))


def _mk_agent(tmp_path, monkeypatch, **kwargs):
    from luna_agent.teaching.agent import TeachingAgent

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    return TeachingAgent(
        project_root=str(tmp_path / "proj"),
        config_path=str(tmp_path / "nonexistent.yaml"),
        fresh=kwargs.pop("fresh", True),
        **kwargs,
    )


def _fake_read_agent(tmp_path, monkeypatch, calls):
    agent = _mk_agent(tmp_path, monkeypatch)
    tool = Tool(name="read", description="读文件", parameters={"path": {"type": "string"}},
                handler=lambda a: f"内容:{a['path']}", readonly=True)
    agent.tool_map = {"read": tool}
    agent._all_tools = [tool]
    agent.doom_loop_threshold = 3
    return agent


class TestOverflowRecovery:
    def test_overflow_recovers_with_prune_and_retry(self, tmp_path, monkeypatch):
        """provider 报上下文超限 → prune 旧工具输出 → 重试成功。"""
        agent = _mk_agent(tmp_path, monkeypatch)
        agent.messages = []
        for i in range(3):
            agent.messages += [
                {"role": "user", "content": f"u{i}"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"t{i}", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": f"t{i}", "content": "x" * 400},
            ]
        agent.messages.append({"role": "user", "content": "final"})

        overflow = Exception("Error code: 400 - context_length_exceeded: maximum context exceeded")
        llm = ScriptedLLM([overflow, [_text_chunk("恢复成功")]])
        agent.llm = llm
        out: list[str] = []
        result = agent.chat("final", on_stream=out.append)
        assert result == "恢复成功"
        assert llm.calls == 2  # 失败一次 + 重试一次
        assert agent._pruned_tools  # prune 确实释放了旧工具输出

    def test_non_overflow_error_reraises_without_retry(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch)
        agent.messages = [{"role": "user", "content": "hi"}]
        llm = ScriptedLLM([RuntimeError("provider boom"), [_text_chunk("不该到达")]])
        agent.llm = llm
        with pytest.raises(RuntimeError, match="provider boom"):
            agent.chat("hi")
        assert llm.calls == 1  # 非超限错误：不重试，原错误上抛

    def test_overflow_without_cleanable_content_reraises(self, tmp_path, monkeypatch):
        """无可清理内容（单条消息）→ 恢复未推进 → 原错误权威上抛，不空转重试。"""
        agent = _mk_agent(tmp_path, monkeypatch)
        agent.messages = [{"role": "user", "content": "hi"}]
        overflow = Exception("context_length_exceeded")
        llm = ScriptedLLM([overflow, overflow])
        agent.llm = llm
        with pytest.raises(Exception, match="context_length_exceeded"):
            agent.chat("hi")
        assert llm.calls == 1  # 未推进 → 不重试


class TestToolTerminalStatus:
    """v2.13 轻量工具终态化：TOOL_DONE 带 status + 停止路径补中断结果（OpenWorker 模式）。"""

    def test_success_status_emitted(self, tmp_path, monkeypatch):
        from luna_agent.engine.events import EventType

        agent = _fake_read_agent(tmp_path, monkeypatch, [])
        done_events = []
        agent.events.on(EventType.TOOL_DONE.value, done_events.append)
        agent._execute_tool("read", {"path": "a.py"})
        # _execute_tool 不发 DONE（发 DONE 的是 _append_tool_results）——经工具结果路径验证
        tool_calls = {0: {"id": "c1", "name": "read", "arguments": '{"path": "a.py"}'}}
        agent._append_tool_results(tool_calls)
        assert len(done_events) == 1
        assert done_events[0].data["status"] == "success"

    def test_failed_status_emitted(self, tmp_path, monkeypatch):
        from luna_agent.engine.events import EventType
        from luna_agent.teaching.tools import Tool

        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        run_tool = Tool(name="run", description="d",
                        parameters={"command": {"type": "string"}},
                        handler=lambda a: "[run-failed] 测试失败")
        agent.tool_map = {"run": run_tool}
        agent._all_tools = [run_tool]
        done_events = []
        agent.events.on(EventType.TOOL_DONE.value, done_events.append)
        agent._append_tool_results({0: {"id": "c1", "name": "run", "arguments": '{"command": "x"}'}})
        assert done_events[0].data["status"] == "failed"

    def test_cancel_completes_remaining_tools_with_interrupted(self, tmp_path, monkeypatch):
        """停止路径：未执行工具补 interrupted 结果消息，handler 不执行，杜绝孤儿。"""
        import threading

        from luna_agent.engine.events import EventType

        agent = _fake_read_agent(tmp_path, monkeypatch, [])
        done_events = []
        agent.events.on(EventType.TOOL_DONE.value, done_events.append)
        ev = threading.Event()
        ev.set()
        calls = []

        class CountingTool:
            def __init__(self):
                self.calls = 0

        counter = CountingTool()

        def handler(args):
            counter.calls += 1
            return "ok"

        from luna_agent.teaching.tools import Tool

        agent.tool_map["read"] = Tool(name="read", description="d",
                                      parameters={"path": {"type": "string"}},
                                      handler=handler, readonly=True)
        agent._all_tools = [agent.tool_map["read"]]
        tool_calls = {
            0: {"id": "c1", "name": "read", "arguments": '{"path": "a.py"}'},
            1: {"id": "c2", "name": "read", "arguments": '{"path": "b.py"}'},
        }
        agent._append_tool_results(tool_calls, cancel_event=ev)
        assert counter.calls == 0  # 已停止：不执行
        assert all(e.data["status"] == "interrupted" for e in done_events)
        tool_msgs = [m for m in agent.messages if m.get("role") == "tool"]
        assert len(tool_msgs) == 2
        assert all(m["content"] == "interrupted by user" for m in tool_msgs)  # 无孤儿    def test_veto_sets_pending_correction(self, tmp_path, monkeypatch):
        agent = _fake_read_agent(tmp_path, monkeypatch, [])
        for _ in range(2):
            agent._execute_tool("read", {"path": "a.py"})
        assert agent._pending_correction is None
        agent._execute_tool("read", {"path": "a.py"})  # 第 3 次 → veto
        assert agent._pending_correction is not None
        assert "已被拦截" in agent._pending_correction

    def test_loop_injects_correction_before_next_request(self, tmp_path, monkeypatch):
        """veto 后下一次请求前注入 system 纠正（工具结果之外的第二重信号）。"""
        agent = _fake_read_agent(tmp_path, monkeypatch, [])
        agent.max_turns = 10
        script = [
            [_tool_call_chunk("read", '{"path": "a.py"}')],   # 第 1 次执行
            [_tool_call_chunk("read", '{"path": "a.py"}')],   # 第 2 次执行
            [_tool_call_chunk("read", '{"path": "a.py"}')],   # 第 3 次 → veto
            [_text_chunk("好的，我换个方式")],                    # 纠正后给出文本
        ]
        llm = ScriptedLLM(script)
        agent.llm = llm
        result = agent.chat("读一下", on_stream=lambda _: None)
        assert "我换个方式" in result
        assert llm.calls == 4
        # 第 4 次请求的消息里包含 system 纠正指令（在下一次请求前注入）
        last_messages = llm.sent[3]
        corrections = [m for m in last_messages if m.get("role") == "system" and "已被拦截" in str(m.get("content", ""))]
        assert len(corrections) == 1


class TestDebugRetryToggle:
    """debug_retry 配置开关：关闭时 run 失败不再注入纠正重试（策略控制走配置，ADR #18）。"""

    def _mk_run_agent(self, tmp_path, monkeypatch):
        from luna_agent.teaching.tools import Tool

        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        run_tool = Tool(name="run", description="d",
                        parameters={"command": {"type": "string"}},
                        handler=lambda a: "[run-failed] 测试失败")
        agent.tool_map = {"run": run_tool}
        agent._all_tools = [run_tool]
        return agent

    @staticmethod
    def _run_fail_then_text_script():
        tc = SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name="run", arguments='{"command": "x"}'))
        return [
            [_chunk(_delta(content=None, reasoning_content=None, tool_calls=[tc]), finish_reason="tool_calls")],
            [_text_chunk("ok")],
        ]

    def test_debug_retry_disabled_no_correction_injected(self, tmp_path, monkeypatch):
        agent = self._mk_run_agent(tmp_path, monkeypatch)
        agent.debug_retry_enabled = False
        llm = ScriptedLLM(self._run_fail_then_text_script())
        agent.llm = llm
        result = agent.chat("跑一下")
        assert result == "ok"  # 失败后不再重试/总结，直接下一轮正常结束
        assert not any("修复方案重试" in str(m.get("content", "")) for m in agent.messages)

    def test_debug_retry_enabled_still_injects(self, tmp_path, monkeypatch):
        agent = self._mk_run_agent(tmp_path, monkeypatch)
        llm = ScriptedLLM(self._run_fail_then_text_script())
        agent.llm = llm
        agent.chat("跑一下")
        assert any("修复方案重试" in str(m.get("content", "")) for m in agent.messages)  # 默认开启：行为不变
