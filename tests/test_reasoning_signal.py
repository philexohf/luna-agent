"""思考中信号测试 — v4 推理流触发 on_reason 且不混入正文。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.teaching.agent as agent_mod  # noqa: E402


def _delta(**kw):
    return SimpleNamespace(**kw)


def _chunk(delta):
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


class _FakeLLM:
    """只提供 chat_stream()，产出预置 chunk（与生产 LLMClient 流式结构一致）。"""

    def __init__(self, chunks):
        self.chunks = chunks
        self.last_usage = None

    def chat_stream(self, messages, tools=None):
        yield from self.chunks


@pytest.fixture(autouse=True)
def _isolate_agent_root(tmp_path, monkeypatch):
    fake_root = str(tmp_path / "agent_root")
    monkeypatch.setattr(agent_mod, "agent_root", lambda: fake_root)


@pytest.fixture()
def agent(tmp_path, monkeypatch):
    from luna_agent.teaching.agent import TeachingAgent

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    return TeachingAgent(
        project_root=str(tmp_path / "proj"),
        config_path=str(tmp_path / "nonexistent.yaml"),
        fresh=True,
    )


def test_reasoning_forwarded_not_mixed_into_text(agent):
    """reasoning_content 只进 on_reason 回调，不进正文；文本正常聚合。"""
    agent.llm = _FakeLLM([
        _chunk(_delta(content=None, tool_calls=None, reasoning_content="")),
        _chunk(_delta(content=None, tool_calls=None, reasoning_content="让我想想")),
        _chunk(_delta(content="答案是 42", tool_calls=None, reasoning_content=None)),
    ])
    reasons: list[str] = []
    texts: list[str] = []
    tool_calls, text, finish, reasoning = agent._stream_turn(texts.append, on_reason=reasons.append)
    assert reasons == ["让我想想"]
    assert reasoning == "让我想想"
    assert "".join(texts) == "答案是 42"
    assert text == "答案是 42"
    assert tool_calls == {}
    assert finish == ""  # 测试 chunk 无 finish_reason 字段 → 空串（向后兼容）


def test_no_reasoning_no_callback_fires(agent):
    """无推理的模型（deepseek-chat）：on_reason 不触发，行为不变。"""
    agent.llm = _FakeLLM([
        _chunk(_delta(content="直接回答", tool_calls=None, reasoning_content=None)),
    ])
    reasons: list[str] = []
    texts: list[str] = []
    _, text, _, reasoning = agent._stream_turn(texts.append, on_reason=reasons.append)
    assert reasons == []
    assert reasoning == ""
    assert text == "直接回答"
