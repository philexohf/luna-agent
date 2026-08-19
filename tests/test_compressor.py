"""上下文压缩测试 — teaching/compressor.py（LLM 摘要 + 降级截断）。"""

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luna_agent.teaching.compressor import ContextCompressor  # noqa: E402


def _llm_returning(text):
    class FakeLLM:
        def chat(self, messages):
            return text
    return FakeLLM()


def _llm_raising():
    class FakeLLM:
        def chat(self, messages):
            raise RuntimeError("LLM 挂了")
    return FakeLLM()


def _llm_stream_only(chunks):
    """模拟生产 LLMClient：只有 chat_stream()（OpenAI 流式 chunk 结构）。"""

    class FakeStreamLLM:
        def chat_stream(self, messages):
            return iter(
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=c))])
                for c in chunks
            )
    return FakeStreamLLM()


def _messages(n):
    msgs = [{"role": "system", "content": "系统提示"}]
    for i in range(n):
        msgs.append({"role": "user", "content": f"问题{i}"})
        msgs.append({"role": "assistant", "content": f"回答{i}"})
    return msgs


def _llm_capturing(response):
    """返回 (llm, messages_box)：chat() 记录收到的消息供断言。"""

    class CapturingLLM:
        def __init__(self):
            self.messages = []

        def chat(self, messages):
            self.messages.append(messages)
            return response

    llm = CapturingLLM()
    return llm


class TestAnchoredSummary:
    """锚定摘要（对齐 OpenCode）：有旧摘要时要求更新合并而非重新生成。"""

    def test_summarize_without_prior(self):
        llm = _llm_capturing("新摘要")
        c = ContextCompressor(llm)
        out = c.summarize([{"role": "user", "content": "旧对话"}])
        assert out == "新摘要"
        assert "<previous-summary>" not in llm.messages[0][0]["content"]

    def test_summarize_with_prior_requests_update(self):
        llm = _llm_capturing("更新后的摘要")
        c = ContextCompressor(llm)
        c.summarize([{"role": "user", "content": "新对话"}], prior_summary="旧摘要内容")
        system = llm.messages[0][0]["content"]
        assert "<previous-summary>" in system
        assert "旧摘要内容" in system
        assert "更新" in system

    def test_summarize_prior_failure_returns_empty(self):
        c = ContextCompressor(_llm_raising())
        assert c.summarize([{"role": "user", "content": "x"}], prior_summary="旧") == ""


class TestContextCompressor:
    def test_no_compress_below_threshold(self):
        c = ContextCompressor(_llm_returning("摘要"))
        msgs = _messages(2)  # 5 条 ≤ keep_recent 6
        assert c.compress(msgs, keep_recent=6) == msgs

    def test_compress_injects_summary(self):
        c = ContextCompressor(_llm_returning("学生问了 Transformer 结构"))
        msgs = _messages(6)  # 13 条 > 6
        out = c.compress(msgs, keep_recent=6)
        assert len(out) < len(msgs)
        sys_summary = [m for m in out if m.get("role") == "system" and "上下文摘要" in str(m.get("content", ""))]
        assert len(sys_summary) == 1
        assert "Transformer 结构" in sys_summary[0]["content"]

    def test_fallback_truncation_on_llm_failure(self):
        c = ContextCompressor(_llm_raising())
        msgs = _messages(6)
        out = c.compress(msgs, keep_recent=6)
        # 降级：保留 1 条 system + 最近 keep_recent 条
        assert len(out) == 1 + 6
        assert out[-1]["content"] == "回答5"

    def test_fallback_truncation_on_empty_summary(self):
        c = ContextCompressor(_llm_returning(""))
        msgs = _messages(6)
        out = c.compress(msgs, keep_recent=6)
        assert len(out) == 1 + 6

    def test_system_prefix_preserved(self):
        c = ContextCompressor(_llm_returning("摘要"))
        msgs = _messages(4)
        out = c.compress(msgs, keep_recent=6)
        # system 消息保留在最前
        assert out[0]["role"] == "system"
        assert out[0]["content"] == "系统提示"

    def test_chat_stream_only_llm(self):
        """只有 chat_stream() 的 LLM（生产 LLMClient）也能流式收集压缩，不再静默降级截断。"""
        c = ContextCompressor(_llm_stream_only(["学生问了 ", "Transformer 结构"]))
        msgs = _messages(6)
        out = c.compress(msgs, keep_recent=6)
        sys_summary = [m for m in out if m.get("role") == "system" and "上下文摘要" in str(m.get("content", ""))]
        assert len(sys_summary) == 1
        assert "Transformer 结构" in sys_summary[0]["content"]
