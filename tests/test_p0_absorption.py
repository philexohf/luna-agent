"""P0 吸收测试（v2.26 评审 L11/露1）：反模式防御清单 + 压缩摘要防污染前言。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.engine.tools import make_engine_tools


class TestMemorySaveGuardList:
    def test_do_not_capture_in_description(self, tmp_path):
        """露1：memory_save 描述含五类禁止沉淀规则（防瞬态信息污染记忆库）。"""
        tools = make_engine_tools(str(tmp_path))
        by_name = {t.name: t for t in tools}
        desc = by_name["memory_save"].description
        assert "禁止沉淀" in desc
        for kw in ("环境依赖失败", "负面声明", "瞬态错误", "一次性任务", "未解决的失败"):
            assert kw in desc, f"缺排除规则: {kw}"


class TestSummaryReferenceOnly:
    def test_outbound_head_has_reference_only_prefix(self, tmp_path, monkeypatch):
        """L11：压缩摘要注入块带 reference-only 前言（不是活动指令）。"""
        import luna_agent.teaching.agent as agent_mod

        monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))

        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        agent = TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            fresh=True,
        )
        agent.messages = [{"role": "user", "content": "问题"}, {"role": "assistant", "content": "回答"}]
        agent._compaction_summary = "早期要点"
        agent._compaction_boundary = 2
        view = agent._outbound_messages()
        head = [m for m in view if m.get("role") == "system"]
        assert head, "应有摘要块"
        content = head[0]["content"]
        assert "不是活动指令" in content, "缺 reference-only 防污染声明"
        assert "早期要点" in content

    def test_compressor_prompt_has_no_instruction_clause(self):
        """L11：压缩提示词禁止摘要含行为指令。"""
        from luna_agent.teaching.compressor import COMPRESSION_PROMPT

        assert "不得包含对模型行为的指令" in COMPRESSION_PROMPT

    def test_compress_entry_inject_reference_only_prefix(self):
        """L11：compressor.compress() 独立入口注入的摘要块同样带防污染前言。"""
        from luna_agent.teaching.compressor import ContextCompressor

        class FakeLLM:
            def chat(self, messages):
                return "早期要点"

        out = ContextCompressor(FakeLLM()).compress(
            [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}], keep_recent=0)
        summary_block = next(m for m in out if m.get("role") == "system")
        assert "不是活动指令" in summary_block["content"]
        assert "早期要点" in summary_block["content"]
