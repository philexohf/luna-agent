"""P1 吸收测试（v2.26）：L4 技能层 / kind 分离 / verify-on-stop / aux 路由 / drift guard。"""

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.teaching_skill import TeachingSkillStore, STALE_DAYS


class TestTeachingSkillStore:
    def test_record_and_hit(self, tmp_path):
        store = TeachingSkillStore(str(tmp_path))
        store.record_skill("一元二次方程", "先用判别式判断根的情况")
        assert len(store.list_active_skills()) == 1
        store.hit_skill("一元二次方程")
        skills = store.list_active_skills()
        assert skills[0]["hit_count"] == 1

    def test_record_updates_same_topic(self, tmp_path):
        store = TeachingSkillStore(str(tmp_path))
        store.record_skill("t", "教法A")
        store.hit_skill("t")
        store.record_skill("t", "教法B")
        skills = store.list_active_skills()
        assert len(skills) == 1 and skills[0]["approach"] == "教法B"
        assert skills[0]["hit_count"] == 0  # 重置命中计时

    def test_stale_advance(self, tmp_path):
        store = TeachingSkillStore(str(tmp_path))
        store.record_skill("t", "教法")
        # 手动把 last_hit_at 拨旧超过 STALE_DAYS
        store._data["skills"][0]["last_hit_at"] = time.time() - (STALE_DAYS + 1) * 86400
        store._save()
        assert store.list_active_skills() == []  # 衰减推进为 stale，不再注入
        assert store._data["skills"][0]["state"] == "stale"

    def test_render_block(self, tmp_path):
        store = TeachingSkillStore(str(tmp_path))
        assert store.render_skills_block() == ""
        store.record_skill("topic1", "教法1")
        block = store.render_skills_block()
        assert "教学技能卡" in block and "topic1" in block and "教法1" in block


class TestMemoryKind:
    def test_kind_tag_written(self, tmp_path):
        from luna_agent.teaching.memory import MemoryStore

        store = MemoryStore(str(tmp_path), namespace="luna", user_id="u1")
        store.save("topic-a", "做法内容", kind="procedure")
        text = (Path(store.base) / "topic-a.md").read_text(encoding="utf-8")
        assert "[kind: procedure]" in text

    def test_kind_default_fact(self, tmp_path):
        from luna_agent.teaching.memory import MemoryStore

        store = MemoryStore(str(tmp_path), namespace="luna", user_id="u1")
        store.save("topic-b", "事实内容")
        text = (Path(store.base) / "topic-b.md").read_text(encoding="utf-8")
        assert "[kind: procedure]" not in text

    def test_procedure_weighted_in_search(self, tmp_path):
        from luna_agent.teaching.memory import MemoryStore

        store = MemoryStore(str(tmp_path), namespace="luna", user_id="u1")
        store.save("fact-x", "含 关键词 的事实", kind="fact")
        store.save("proc-x", "含 关键词 的做法", kind="procedure")
        hits = store.search("关键词")
        assert hits[0].topic == "proc-x", "procedure 条目应加权优先"

    def test_memory_save_tool_kind_validation(self, tmp_path):
        from luna_agent.engine.tools import make_engine_tools

        tools = {t.name: t for t in make_engine_tools(str(tmp_path))}
        # 非法 kind 拒绝（memory_store 未启用——先验证 schema 存在）
        schema = tools["memory_save"].parameters
        assert "kind" in schema
        assert schema["kind"]["optional"] is True


class TestSkillHitRuntime:
    """对1 运行时接线（v2.26 补）：turn 回复引用注入技能卡 → hit_skill 保活。"""

    def _mk(self, tmp_path, monkeypatch):
        import luna_agent.teaching.agent as agent_mod

        monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))
        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        return TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            fresh=True,
        )

    def test_chat_reply_citing_topic_hits(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        agent = self._mk(tmp_path, monkeypatch)
        agent.skill_store.record_skill("一元二次方程", "先用判别式判断根的情况")

        def fake_stream(messages, tools=None):
            delta = SimpleNamespace(content="关于一元二次方程，我们先看判别式",
                                    reasoning_content=None, tool_calls=None)
            return iter([SimpleNamespace(choices=[SimpleNamespace(delta=delta)])])

        llm = type("L", (), {"last_usage": None})()
        llm.chat_stream = fake_stream
        agent.llm = llm
        agent.chat("讲讲")
        card = agent.skill_store.list_active_skills()[0]
        assert card["hit_count"] == 1, "chat 回复引用 topic 应命中技能卡"

    def test_approach_fragment_hits(self, tmp_path, monkeypatch):
        agent = self._mk(tmp_path, monkeypatch)
        agent.skill_store.record_skill("t1", "先用判别式判断根的情况")
        agent.messages = [
            {"role": "user", "content": "问"},
            {"role": "assistant", "content": "我建议先用判别式判断根（措辞改写）"},
        ]
        agent._hit_skills_from_turn()
        card = agent.skill_store.list_active_skills()[0]
        assert card["hit_count"] == 1, "approach 片段出现应命中"

    def test_unrelated_reply_no_hit(self, tmp_path, monkeypatch):
        agent = self._mk(tmp_path, monkeypatch)
        agent.skill_store.record_skill("t1", "先用判别式判断根的情况")
        agent.messages = [
            {"role": "user", "content": "问"},
            {"role": "assistant", "content": "今天天气不错"},
        ]
        agent._hit_skills_from_turn()
        card = agent.skill_store.list_active_skills()[0]
        assert card["hit_count"] == 0


class TestSkillSaveTool:
    """对1 沉淀入口（v2.26 补）：teaching_skill_save 工具写入技能卡。"""

    def _tools(self, tmp_path):
        from luna_agent.teaching.teaching_skill import TeachingSkillStore
        from luna_agent.teaching.tools import make_tools

        store = TeachingSkillStore(str(tmp_path / "learner"))
        tools = {t.name: t for t in make_tools(str(tmp_path / "proj"), skill_store=store)}
        return tools, store

    def test_tool_registered(self, tmp_path):
        tools, _ = self._tools(tmp_path)
        assert "teaching_skill_save" in tools

    def test_handler_writes_card(self, tmp_path):
        tools, store = self._tools(tmp_path)
        out = tools["teaching_skill_save"].handler({
            "topic": "一元二次方程",
            "approach": "先用判别式判断根的情况",
            "evidence": "学生当场做对",
        })
        assert "已沉淀技能卡" in out
        card = store.list_active_skills()[0]
        assert card["topic"] == "一元二次方程"
        assert card["evidence"] == "学生当场做对"

    def test_missing_args_rejected(self, tmp_path):
        tools, store = self._tools(tmp_path)
        assert "参数错误" in tools["teaching_skill_save"].handler({"topic": "", "approach": "x"})
        assert len(store.list_active_skills()) == 0


class TestVerifyOnStop:
    """v2.26 L7：改过代码未验证 → 收尾前注入一次 nudge；笔记豁免；有 run 不触发。"""

    def _mk(self, tmp_path, monkeypatch):
        import luna_agent.teaching.agent as agent_mod

        monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))
        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        agent = TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            fresh=True,
        )
        from unittest.mock import Mock

        return agent, Mock

    def _tc(self, name, args_json, idx=0):
        from types import SimpleNamespace

        tc = SimpleNamespace(
            index=idx, id=f"call_{idx}",
            function=SimpleNamespace(name=name, arguments=args_json),
        )
        return tc

    def test_edit_without_run_triggers_nudge(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        agent, _ = self._mk(tmp_path, monkeypatch)
        from luna_agent.teaching.tools import Tool

        edit = Tool(name="edit", description="改", parameters={"path": {"type": "string"}},
                    handler=lambda a: "已修改")
        agent.tool_map = {"edit": edit}
        agent._all_tools = [edit]
        calls = []

        def fake_stream(messages, tools=None):
            calls.append(messages)
            n = len(calls)
            if n == 1:
                delta = SimpleNamespace(content=None, reasoning_content=None,
                                        tool_calls=[self._tc("edit", '{"path": "a.py"}')])
                return iter([SimpleNamespace(choices=[SimpleNamespace(delta=delta)])])
            delta = SimpleNamespace(content="完成了", reasoning_content=None, tool_calls=None)
            return iter([SimpleNamespace(choices=[SimpleNamespace(delta=delta)])])

        llm = type("L", (), {"last_usage": None})()
        llm.chat_stream = fake_stream
        agent.llm = llm
        agent.chat("改一下")
        nudge = [m for m in agent.messages
                 if m["role"] == "system" and "尚未运行验证" in str(m.get("content", ""))]
        assert nudge, "edit 后未验证应注入 nudge"

    def test_notes_exempt(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        agent, _ = self._mk(tmp_path, monkeypatch)
        from luna_agent.teaching.tools import Tool

        edit = Tool(name="edit", description="改", parameters={"path": {"type": "string"}},
                    handler=lambda a: "已修改")
        agent.tool_map = {"edit": edit}
        agent._all_tools = [edit]
        calls = []

        def fake_stream(messages, tools=None):
            calls.append(messages)
            n = len(calls)
            if n == 1:
                delta = SimpleNamespace(content=None, reasoning_content=None,
                                        tool_calls=[self._tc("edit", '{"path": "笔记.md"}')])
                return iter([SimpleNamespace(choices=[SimpleNamespace(delta=delta)])])
            delta = SimpleNamespace(content="完成了", reasoning_content=None, tool_calls=None)
            return iter([SimpleNamespace(choices=[SimpleNamespace(delta=delta)])])

        llm = type("L", (), {"last_usage": None})()
        llm.chat_stream = fake_stream
        agent.llm = llm
        agent.chat("改笔记")
        nudge = [m for m in agent.messages
                 if m["role"] == "system" and "尚未运行验证" in str(m.get("content", ""))]
        assert not nudge, "笔记类文件不应触发验证 nudge"


class TestAuxModelRouting:
    def test_llm_client_per_call_model(self):
        from unittest.mock import Mock

        from luna_agent.engine.llm import LLMClient, LLMConfig

        client = LLMClient(LLMConfig(model="deepseek-chat"))
        mock_client = Mock()
        client._ensure_client = Mock(return_value=mock_client)
        client._wrap_stream = Mock(return_value=iter([]))
        client.chat_stream([{"role": "user", "content": "x"}], model="deepseek-v4-flash")
        kwargs = mock_client.chat.completions.create.call_args.kwargs
        assert kwargs["model"] == "deepseek-v4-flash"

    def test_compressor_passes_aux_model(self):
        from luna_agent.teaching.compressor import ContextCompressor

        captured = {}

        class FakeLLM:
            def chat(self, messages, model=None):
                captured["model"] = model
                return "摘要"

        ContextCompressor(FakeLLM(), aux_model="weak-model").compress(
            [{"role": "user", "content": "长对话内容，需要压缩。"}], keep_recent=0)
        assert captured["model"] == "weak-model"

    def test_compressor_none_aux_uses_old_signature(self):
        """aux_model=None → 旧签名调用（mock 兼容）。"""
        from luna_agent.teaching.compressor import ContextCompressor

        class FakeLLM:
            def chat(self, messages):
                return "摘要"

        out = ContextCompressor(FakeLLM()).compress(
            [{"role": "user", "content": "长对话内容，需要压缩。"}], keep_recent=0)
        assert len(out) == 1  # 摘要 system 块
        assert "摘要" in out[0]["content"]


class TestDriftGuard:
    def test_external_modification_rejected(self, tmp_path):
        from luna_agent.teaching.memory import MemoryStore

        store = MemoryStore(str(tmp_path), namespace="luna", user_id="u1")
        store.save("topic", "原始内容")
        # 触发缓存：read 一次
        assert "原始内容" in store._read(store._topic_path("topic"))
        # Windows 文件时间戳按系统时间刻度记录：与上次写落在同一刻度则 mtime 不变（曾 4/5 flaky），
        # 跨过刻度再做外部写，确保 drift guard 可检测（对齐 test_compressor 的 sleep 余量先例）
        time.sleep(0.02)
        # 外部修改（绕过 MemoryStore 直接写盘）
        path = store._topic_path("topic")
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n外部改动\n")
        with pytest.raises(RuntimeError, match="外部修改"):
            store.save("topic", "新内容")
        # 快照保留
        baks = list(Path(store.base).glob("topic.md.bak.*"))
        assert baks, "应保留外部版本快照"

    def test_normal_append_unaffected(self, tmp_path):
        from luna_agent.teaching.memory import MemoryStore

        store = MemoryStore(str(tmp_path), namespace="luna", user_id="u1")
        store.save("topic", "第一段")
        store._read(store._topic_path("topic"))  # 建缓存
        path = store.save("topic", "第二段")
        text = Path(path).read_text(encoding="utf-8")
        assert "第一段" in text and "第二段" in text
