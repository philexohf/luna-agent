"""max-tokens sticky 测试（v2.26）：finish_reason=length 不再被当正常完成返回。

对齐 DSH：触顶后「这轮没写完」钉死——注入纠正让模型补完；连续截断至轮数耗尽兜底。
"""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.teaching.agent as agent_mod  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_agent_root(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))


def _mk_agent(tmp_path, monkeypatch):
    from luna_agent.teaching.agent import TeachingAgent

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    return TeachingAgent(
        project_root=str(tmp_path / "proj"),
        config_path=str(tmp_path / "nonexistent.yaml"),
        fresh=True,
    )


def _delta(content="", finish_reason="", tool_calls=None):
    return SimpleNamespace(content=content, finish_reason=finish_reason,
                           tool_calls=tool_calls, reasoning_content=None)


def _chunk(delta):
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)])


def _chunk_with_finish(delta, finish_reason):
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)])


def _sequence(*items):
    """构造流：每个元素为 str（普通 chunk）或 (content, finish_reason) 二元组。"""

    def gen():
        for item in items:
            if isinstance(item, tuple):
                body, fr = item
                yield _chunk_with_finish(_delta(body, fr), fr)
            else:
                yield _chunk(_delta(item))
    return gen()


class TestMaxTokensSticky:
    def test_length_triggers_correction_then_resume(self, tmp_path, monkeypatch):
        """第一轮触顶 → 注入纠正 → 第二轮补完（stop）→ 返回完整文本。"""
        agent = _mk_agent(tmp_path, monkeypatch)
        calls = []

        def fake_stream(messages, tools=None):
            calls.append(messages)
            n = len(calls)
            if n == 1:
                return _sequence(("上半段回答", "length"))
            return _sequence(("下半段回答", "stop"))

        llm = Mock()
        llm.chat_stream = Mock(side_effect=fake_stream)
        llm.last_usage = None
        agent.llm = llm
        streamed: list[str] = []
        result = agent.chat("讲一讲量子计算", on_stream=lambda t: streamed.append(t))
        # 两轮调用；第二轮的纠正提示已注入历史
        assert len(calls) == 2
        corrections = [m for m in agent.messages
                       if m["role"] == "system" and "长度限制被截断" in str(m.get("content", ""))]
        assert corrections, "未注入截断纠正"
        # 流式输出 = 两段拼接（半截 + 续写）；返回值 = 最后一轮文本
        assert "".join(streamed) == "上半段回答下半段回答"
        assert result == "下半段回答"

    def test_normal_stop_single_call(self, tmp_path, monkeypatch):
        """正常一轮 stop：无纠正、单次调用（回归——新逻辑零影响）。"""
        agent = _mk_agent(tmp_path, monkeypatch)
        calls = []

        def fake_stream(messages, tools=None):
            calls.append(messages)
            return _sequence(("完整回答", "stop"))

        llm = Mock()
        llm.chat_stream = Mock(side_effect=fake_stream)
        llm.last_usage = None
        agent.llm = llm
        result = agent.chat("你好")
        assert len(calls) == 1
        assert result == "完整回答"
        assert not any("被截断" in str(m.get("content", "")) for m in agent.messages)

    def test_repeated_length_reaches_max_turns(self, tmp_path, monkeypatch):
        """每轮都截断 → 轮数耗尽兜底返回带提示的文本。"""
        agent = _mk_agent(tmp_path, monkeypatch)
        agent.max_turns = 3  # 压小轮数便于测试

        def fake_stream(messages, tools=None):
            return _sequence(("又一段", "length"))

        llm = Mock()
        llm.chat_stream = Mock(side_effect=fake_stream)
        llm.last_usage = None
        agent.llm = llm
        result = agent.chat("长回答")
        assert "不完整" in result
        assert agent.llm.chat_stream.call_count == agent.max_turns

    def test_sticky_not_reset_by_empty_step(self, tmp_path, monkeypatch):
        """触顶后模型空转（无文本 stop）→ 不把半截当完成返回，继续纠正直到真正补完。"""
        agent = _mk_agent(tmp_path, monkeypatch)
        calls = []

        def fake_stream(messages, tools=None):
            calls.append(messages)
            n = len(calls)
            if n == 1:
                return _sequence(("半截分析", "length"))
            if n == 2:
                return _sequence(("", "stop"))  # 空转：无产出
            return _sequence(("补完内容", "stop"))

        llm = Mock()
        llm.chat_stream = Mock(side_effect=fake_stream)
        llm.last_usage = None
        agent.llm = llm
        streamed: list[str] = []
        result = agent.chat("多步任务", on_stream=lambda t: streamed.append(t))
        assert len(calls) == 3, "空转步应触发纠正继续，而非返回半截"
        assert "".join(streamed) == "半截分析补完内容"
        assert result == "补完内容"
