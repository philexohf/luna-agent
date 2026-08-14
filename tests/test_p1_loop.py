"""P1 主循环测试 — chat 锁串行化 + 排队取消 + Model-visible ⟺ logged 不变量。"""

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.core.agent as agent_mod  # noqa: E402


def _delta(**kw):
    return SimpleNamespace(**kw)


def _chunk(delta):
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def _text_chunk(text):
    return _chunk(_delta(content=text, reasoning_content=None, tool_calls=None))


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
    from luna_agent.core.agent import TeachingAgent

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
