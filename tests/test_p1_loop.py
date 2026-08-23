"""P1 主循环测试 — chat 锁串行化 + 排队取消 + Model-visible ⟺ logged 不变量。"""

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.teaching.agent as agent_mod  # noqa: E402


def _delta(**kw):
    return SimpleNamespace(**kw)


def _chunk(delta, finish_reason=None):
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)])


def _text_chunk(text):
    return _chunk(_delta(content=text, reasoning_content=None, tool_calls=None))


def _finish_text_chunk(text, reason):
    return _chunk(_delta(content=text, reasoning_content=None, tool_calls=None), finish_reason=reason)


class BlockingLLM:
    """第一次请求阻塞在 release 上，用于证明第二个 chat 等在锁外。"""

    def __init__(self):
        self.calls = 0
        self.sent: list[list[dict]] = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.last_usage = None

    def chat_stream(self, messages, tools=None):
        self.sent.append(list(messages))
        self.calls += 1
        if self.calls == 1:
            self.entered.set()
            self.release.wait(5)
        return iter([_text_chunk("ok")])


@pytest.fixture(autouse=True)
def _isolate_agent_root(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))


def _mk_agent(tmp_path, monkeypatch, **kwargs):
    from luna_agent.teaching.agent import TeachingAgent

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    return TeachingAgent(
        project_root=str(tmp_path / "proj"),
        config_path=str(tmp_path / "nonexistent.yaml"),
        **kwargs,
    )


class TestChatLockSerialization:
    def test_concurrent_chats_serialized_in_order(self, tmp_path, monkeypatch):
        """P1：chat 锁串行化——第二个请求阻塞，消息顺序 = 到达顺序。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        llm = BlockingLLM()
        agent.llm = llm
        results = {}

        t1 = threading.Thread(target=lambda: results.__setitem__("A", agent.chat("A")))
        t1.start()
        assert llm.entered.wait(5)  # 第一个 chat 已持锁并发出请求
        t2 = threading.Thread(target=lambda: results.__setitem__("B", agent.chat("B")))
        t2.start()
        time.sleep(0.3)
        assert llm.calls == 1  # B 阻塞在锁外，未发起请求
        llm.release.set()
        t1.join(5)
        t2.join(5)
        assert results == {"A": "ok", "B": "ok"}
        users = [m["content"] for m in agent.messages if m.get("role") == "user"]
        assert users == ["A", "B"]
        # B 的请求发生在 A 完成后：其请求视图包含两条 user 消息
        assert [m["content"] for m in llm.sent[1] if m.get("role") == "user"] == ["A", "B"]

    def test_cancelled_before_lock_skips(self, tmp_path, monkeypatch):
        """P1：排队期间被取消的消息拿锁后直接跳过，不污染历史。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        ev = threading.Event()
        ev.set()  # 已在排队时被取消
        result = agent.chat("排队但被取消", cancel_event=ev)
        assert result == ""
        assert not any(str(m.get("content", "")) == "排队但被取消" for m in agent.messages)


class TestMidStreamCancel:
    """⏹ 停止在单个长响应内生效（v4 思考模式下单响应可达分钟级，此前只在轮次边界检查）。"""

    def test_cancel_mid_stream_stops_without_partial_append(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        ev = threading.Event()

        class CancelLLM:
            last_usage = None

            def chat_stream(self, messages, tools=None):
                def gen():
                    yield _chunk(_delta(content="部分回答", reasoning_content=None, tool_calls=None))
                    ev.set()  # 模拟客户端断开 → server cancel_event 置位
                    yield _chunk(_delta(content="更多内容", reasoning_content=None, tool_calls=None))

                return gen()

        agent.llm = CancelLLM()
        result = agent.chat("hi", cancel_event=ev)
        assert result == ""  # 中断后返回空
        # partial 文本不落历史（UI 已展示的部分即最终展示）
        assert not any("部分回答" in str(m.get("content", "")) for m in agent.messages)
        assert not any("更多内容" in str(m.get("content", "")) for m in agent.messages)


class TestFinishReasonTermination:
    """finish_reason 终止语义（对齐 OpenCode）——治「stop 却带截断 tool_calls」的边界循环。"""

    class ScriptedLLM:
        last_usage = None

        def __init__(self, script):
            self.script = script
            self.calls = 0

        def chat_stream(self, messages, tools=None):
            i = self.calls
            self.calls += 1
            return iter(self.script[i])

    def _tc_delta(self, idx=0, cid="call_1", name="read", args='{"path": "a.py"}'):
        tc = SimpleNamespace(
            index=idx, id=cid,
            function=SimpleNamespace(name=name, arguments=args),
        )
        return _delta(content=None, reasoning_content=None, tool_calls=[tc])

    def test_stop_with_incomplete_tool_calls_terminates(self, tmp_path, monkeypatch):
        """provider 返回 stop 却带 id/name 缺失的截断工具 → 丢弃并终止，不执行、不死循环。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        agent._all_tools = []
        agent.tool_map = {}
        incomplete = SimpleNamespace(
            index=0, id=None, function=SimpleNamespace(name=None, arguments='{"path": "a.py"}'),
        )
        delta = _delta(content=None, reasoning_content=None, tool_calls=[incomplete])
        llm = self.ScriptedLLM([[_chunk(delta, finish_reason="stop")]])
        agent.llm = llm
        result = agent.chat("读一下")
        assert llm.calls == 1  # 只发了一次请求：终止而非进入下一轮
        assert result == ""
        # 不完整工具不落历史
        assert not any(m.get("role") == "assistant" and m.get("tool_calls") for m in agent.messages)

    def test_tool_calls_finish_continues_loop(self, tmp_path, monkeypatch):
        """finish=tool_calls + 完整工具 → 照常执行并继续循环到文本终止。"""
        from luna_agent.teaching.tools import Tool

        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        tool = Tool(name="read", description="d", parameters={"path": {"type": "string"}},
                    handler=lambda a: "内容", readonly=True)
        agent.tool_map = {"read": tool}
        agent._all_tools = [tool]
        llm = self.ScriptedLLM([
            [_chunk(self._tc_delta(), finish_reason="tool_calls")],
            [_finish_text_chunk("讲完了", "stop")],
        ])
        agent.llm = llm
        assert agent.chat("读") == "讲完了"
        assert llm.calls == 2
        assert any(m.get("role") == "tool" for m in agent.messages)  # 工具执行结果已落历史

    def test_length_finish_returns_text_without_tools(self, tmp_path, monkeypatch):
        """v2.26 max-tokens sticky：length 半截不当完成——注入纠正续写，完整后返回。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        llm = self.ScriptedLLM([
            [_finish_text_chunk("答案第一半", "length")],
            [_finish_text_chunk("答案第二半", "stop")],
        ])
        agent.llm = llm
        streamed: list[str] = []
        result = agent.chat("问", on_stream=lambda t: streamed.append(t))
        assert llm.calls == 2  # 触顶后纠正续写一轮
        assert "".join(streamed) == "答案第一半答案第二半"
        assert result == "答案第二半"
        # 纠正提示已注入历史
        assert any(m["role"] == "system" and "被截断" in str(m.get("content", "")) for m in agent.messages)

    def test_finish_reason_captured_in_step_result(self, tmp_path, monkeypatch):
        """_stream_turn 四元组返回 finish_reason（供上层判定与可观测）。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        llm = self.ScriptedLLM([[_finish_text_chunk("ok", "stop")]])
        agent.llm = llm
        _, _, finish, reasoning = agent._stream_turn(lambda _: None)
        assert finish == "stop"
        assert reasoning == ""

    def _incomplete_tc_chunk(self, finish_reason):
        incomplete = SimpleNamespace(
            index=0, id=None, function=SimpleNamespace(name=None, arguments='{"path": "a.py"}'),
        )
        delta = _delta(content=None, reasoning_content=None, tool_calls=[incomplete])
        return _chunk(delta, finish_reason=finish_reason)

    def test_tool_calls_finish_with_incomplete_tools_terminates(self, tmp_path, monkeypatch):
        """P2 补治：finish=tool_calls + 残缺工具 → 统一过滤后按文本终止，不空转下一轮。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        agent._all_tools = []
        agent.tool_map = {}
        llm = self.ScriptedLLM([[self._incomplete_tc_chunk("tool_calls")]])
        agent.llm = llm
        result = agent.chat("读一下")
        assert llm.calls == 1  # 不白转下一轮
        assert result == ""
        assert not any(m.get("role") == "assistant" and m.get("tool_calls") for m in agent.messages)

    def test_length_finish_with_incomplete_tools_terminates(self, tmp_path, monkeypatch):
        """v2.26 max-tokens sticky：length + 残缺工具调用 → 不当完成终止，纠正续写（防半截降级）。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        agent._all_tools = []
        agent.tool_map = {}
        llm = self.ScriptedLLM([
            [self._incomplete_tc_chunk("length")],
            [_finish_text_chunk("补完内容", "stop")],
        ])
        agent.llm = llm
        streamed: list[str] = []
        result = agent.chat("问一问", on_stream=lambda t: streamed.append(t))
        assert llm.calls == 2  # 残缺工具 + 触顶 → 不终止，纠正后补完
        assert result == "补完内容"
        assert any(m["role"] == "system" and "被截断" in str(m.get("content", "")) for m in agent.messages)


class TestFinalizeTurnExhausted:
    """收尾策略回归：无工具时文本恰好落一次历史；cancel 后不浪费纯文本请求。"""

    def _mk_step(self):
        from luna_agent.teaching.agent import _StepResult

        return _StepResult(text="上一步文本", tool_calls={}, run_failure=None, finish_reason="tool_calls")

    def test_pure_text_finalize_appends_once(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        agent.max_turns = 100
        llm = TestFinishReasonTermination.ScriptedLLM([[_finish_text_chunk("最终回答", "stop")]])
        agent.llm = llm
        result = agent._finalize_turn_exhausted(
            self._mk_step(), 0, lambda _: None, lambda *_: None, None, None, lambda _: None, None,
        )
        assert result == "最终回答"
        hits = [m for m in agent.messages if m.get("role") == "assistant" and str(m.get("content", "")) == "最终回答"]
        assert len(hits) == 1  # 曾重复 append 同一条（1678 行旧 bug）

    def test_cancel_after_tools_skips_second_request(self, tmp_path, monkeypatch):
        """收尾轮执行完工具后已取消 → 不再发起纯文本第二次请求。"""
        import threading

        from luna_agent.teaching.agent import _StepResult
        from luna_agent.teaching.tools import Tool

        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        ev = threading.Event()

        def handler(a):
            ev.set()  # 工具执行过程中用户停止
            return "内容"

        tool = Tool(name="read", description="d", parameters={"path": {"type": "string"}},
                    handler=handler, readonly=True)
        agent.tool_map = {"read": tool}
        agent._all_tools = [tool]

        class ScriptedWithCancel:
            last_usage = None

            def __init__(self):
                self.calls = 0

            def chat_stream(self, messages, tools=None):
                self.calls += 1
                tc = SimpleNamespace(index=0, id="c1", function=SimpleNamespace(name="read", arguments='{"path": "a.py"}'))
                delta = _delta(content="", reasoning_content=None, tool_calls=[tc])
                return iter([_chunk(delta, finish_reason="tool_calls")])

        llm = ScriptedWithCancel()
        agent.llm = llm
        step = _StepResult(text="", tool_calls={}, run_failure=None, finish_reason="tool_calls")
        result = agent._finalize_turn_exhausted(
            step, 0, lambda _: None, lambda *_: None, None, None, lambda _: None, ev,
        )
        assert llm.calls == 1  # 工具执行后已取消：短路，未发起第二次 LLM 请求
        assert result == ""


class TestModelVisibleLogged:
    """P1-2：发送视图是 (canonical, 状态) 的纯函数；恢复后模型可见内容完整。"""

    @staticmethod
    def _build_tool_conversation(agent):
        for i in range(3):
            agent.messages += [
                {"role": "user", "content": f"问题{i}"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"t{i}", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": f"t{i}", "content": f"文件内容{i}" * 50},
            ]
        agent.messages.append({"role": "assistant", "content": "总结回答"})

    def test_outbound_view_is_pure_function(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        self._build_tool_conversation(agent)
        agent._prune_tool_outputs()
        agent._compaction_boundary = 0
        agent._compaction_summary = "早期摘要"

        v1 = agent._outbound_messages()
        v2 = agent._outbound_messages()
        assert v1 == v2  # 确定性：同一状态两次调用结果一致
        assert v1 == agent._build_outbound_view(
            agent.messages, agent._compaction_boundary, agent._compaction_summary, agent._pruned_tools,
        )  # 构造性不变量：视图 = 纯函数(canonical, 状态)
        agent._repair_messages()
        assert agent._outbound_messages() == v1  # 合法历史 repair 不改变视图
        assert "[旧工具结果已清理]" in str(v1)  # prune 占位符生效（视图层）

    def test_restore_outbound_fidelity(self, tmp_path, monkeypatch):
        """autosave → 恢复：全部模型可见内容按序保留、无占位符残留、视图已一致。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        self._build_tool_conversation(agent)
        agent._prune_tool_outputs()
        agent._compaction_boundary = 3
        agent._compaction_summary = "早期摘要"
        originals = [(m.get("role"), str(m.get("content"))) for m in agent.messages]
        agent._autosave()

        restored = _mk_agent(tmp_path, monkeypatch, fresh=True)
        restored._autorestore()
        restored_roles = [(m.get("role"), str(m.get("content"))) for m in restored.messages]
        assert restored_roles[:len(originals)] == originals  # 模型可见内容按序完整保留
        outbound = restored._outbound_messages()
        assert not any("[旧工具结果已清理]" in str(m.get("content", "")) for m in outbound)  # 恢复后无占位符残留
        assert restored._repair_list(list(outbound)) == outbound  # 视图已一致，repair 零变化
