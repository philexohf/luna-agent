"""上下文压缩测试 — core/compressor.py（LLM 摘要 + 降级截断）。"""

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luna_agent.core.compressor import ContextCompressor  # noqa: E402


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
