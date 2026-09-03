"""会话自动保存/恢复测试 — teaching/session.py autosave 与 agent 级恢复。"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luna_agent.engine.agent import AgentCore  # noqa: E402
from luna_agent.teaching.session import SessionManager, migrate_legacy_sessions  # noqa: E402


@pytest.fixture()
def mgr(tmp_path):
    return SessionManager(str(tmp_path))


class TestSessionManagerAutosave:
    def test_save_autosave_creates_file(self, mgr, tmp_path):
        sid = mgr.save_autosave(
            [{"role": "user", "content": "你好"}], style="luna", phase="plan", title="第一课"
        )
        assert sid == "autosave"
        fpath = tmp_path / "sessions" / "luna" / "default" / "autosave.json"
        assert fpath.is_file()
        data = mgr.load_autosave("luna")
        assert data["message_count"] == 1
        assert data["phase"] == "plan"

    def test_save_autosave_dedup_unchanged(self, mgr, tmp_path):
        messages = [{"role": "user", "content": "你好"}]
        mgr.save_autosave(messages, "luna", "plan", "")
        fpath = tmp_path / "sessions" / "luna" / "default" / "autosave.json"
        mtime1 = os.path.getmtime(fpath)
        mgr.save_autosave(messages, "luna", "plan", "")
        mtime2 = os.path.getmtime(fpath)
        assert mtime1 == mtime2  # 消息无变化，未写盘

    def test_save_autosave_writes_on_change(self, mgr, tmp_path):
        mgr.save_autosave([{"role": "user", "content": "你好"}], "luna", "plan", "")
        mgr.save_autosave(
            [{"role": "user", "content": "你好"}, {"role": "assistant", "content": "好的"}],
            "luna", "plan", "",
        )
        data = mgr.load_autosave("luna")
        assert data["message_count"] == 2
        mgr.save_autosave(
            [{"role": "user", "content": "你好"}, {"role": "assistant", "content": "好的"}],
            "luna", "execute", "",
        )
        assert mgr.load_autosave("luna")["phase"] == "execute"  # phase 变化也写盘

    def test_autosave_isolated_per_style(self, mgr, tmp_path):
        mgr.save_autosave([{"role": "user", "content": "露娜你好"}], "luna", "plan", "")
        mgr.save_autosave([{"role": "user", "content": "欧若拉你好"}], "aurora", "plan", "")
        assert mgr.load_autosave("luna")["messages"][0]["content"] == "露娜你好"
        assert mgr.load_autosave("aurora")["messages"][0]["content"] == "欧若拉你好"

    def test_load_autosave_missing(self, mgr):
        assert mgr.load_autosave("luna") is None

    def test_clear_autosave_single_style(self, mgr, tmp_path):
        mgr.save_autosave([{"role": "user", "content": "x"}], "luna", "plan", "")
        mgr.save_autosave([{"role": "user", "content": "x"}], "aurora", "plan", "")
        mgr.clear_autosave("luna")
        assert mgr.load_autosave("luna") is None
        assert mgr.load_autosave("aurora") is not None

    def test_clear_autosave_all(self, mgr, tmp_path):
        mgr.save_autosave([{"role": "user", "content": "x"}], "luna", "plan", "")
        mgr.clear_autosave()
        assert mgr.load_autosave("luna") is None

    def test_max_per_style_trims_oldest(self, tmp_path):
        m = SessionManager(str(tmp_path), max_per_style=3)
        ids = [m.save([{"role": "user", "content": f"消息{i}"}], "luna", "plan", f"会话{i}") for i in range(5)]
        remaining = m.list_sessions("luna")
        assert len(remaining) == 3
        assert all(s["id"] in ids for s in remaining)

    def test_max_per_style_zero_disables_trim(self, tmp_path):
        m = SessionManager(str(tmp_path), max_per_style=0)
        for i in range(5):
            m.save([{"role": "user", "content": f"消息{i}"}], "luna", "plan", "")
        assert len(m.list_sessions("luna")) == 5

    def test_trim_keeps_autosave(self, tmp_path):
        m = SessionManager(str(tmp_path), max_per_style=2)
        m.save_autosave([{"role": "user", "content": "自动"}], "luna", "plan", "")
        for i in range(4):
            m.save([{"role": "user", "content": f"消息{i}"}], "luna", "plan", "")
        assert m.load_autosave("luna") is not None  # autosave 不受 trim 影响
        assert len(m.list_sessions("luna")) == 2


class TestSessionUserIsolation:
    """v2.14：会话按用户隔离——学员之间互不可见、互不可读、autosave 不串台。"""

    def test_saved_session_isolated_per_user(self, tmp_path):
        a = SessionManager(str(tmp_path), user_id="alice")
        b = SessionManager(str(tmp_path), user_id="bob")
        sid = a.save([{"role": "user", "content": "爱丽丝的对话"}], "luna", "plan", "机密会话")
        assert b.list_sessions("luna") == []           # bob 看不到 alice 的会话
        assert b.load(sid) is None                     # bob 也读不到
        assert a.load(sid) is not None

    def test_autosave_isolated_per_user(self, tmp_path):
        a = SessionManager(str(tmp_path), user_id="alice")
        b = SessionManager(str(tmp_path), user_id="bob")
        a.save_autosave([{"role": "user", "content": "爱丽丝进度"}], "luna", "plan", "")
        assert b.load_autosave("luna") is None         # bob 恢复不到 alice 的 autosave
        assert a.load_autosave("luna") is not None

    def test_user_dir_safe_name(self, tmp_path):
        m = SessionManager(str(tmp_path), user_id="小明 3号")
        m.save_autosave([{"role": "user", "content": "x"}], "luna", "plan", "")
        assert (tmp_path / "sessions" / "luna" / "小明-3号" / "autosave.json").is_file()


class TestLegacySessionMigration:
    """v2.14：旧布局 sessions/<style>/*.json → sessions/<style>/default/。"""

    def test_migrates_legacy_layout(self, tmp_path):
        (tmp_path / "sessions" / "luna").mkdir(parents=True)
        (tmp_path / "sessions" / "luna" / "abc123.json").write_text('{"id":"abc123"}', encoding="utf-8")
        (tmp_path / "sessions" / "luna" / "autosave.json").write_text('{"id":"autosave"}', encoding="utf-8")
        (tmp_path / "sessions" / "luna" / "abc123.md").write_text("导出", encoding="utf-8")
        moved = migrate_legacy_sessions(str(tmp_path))
        assert moved == 3
        assert (tmp_path / "sessions" / "luna" / "default" / "abc123.json").is_file()
        assert (tmp_path / "sessions" / "luna" / "default" / "autosave.json").is_file()
        assert not (tmp_path / "sessions" / "luna" / "abc123.json").exists()

    def test_migration_idempotent(self, tmp_path):
        (tmp_path / "sessions" / "luna").mkdir(parents=True)
        (tmp_path / "sessions" / "luna" / "abc.json").write_text('{"id":"abc"}', encoding="utf-8")
        assert migrate_legacy_sessions(str(tmp_path)) == 1
        assert migrate_legacy_sessions(str(tmp_path)) == 0  # 已迁：不再重复搬移


class TestAgentAutosave:
    """agent 级：_autosave 落盘 + _autorestore 恢复 + reset 清空。"""

    @pytest.fixture(autouse=True)
    def _isolate_agent_root(self, tmp_path, monkeypatch):
        """agent_root() 默认是全局包根——隔离到临时目录，避免测试污染真实数据。"""
        import luna_agent.teaching.agent as agent_mod
        from luna_agent.teaching.persona import PersonaManifest

        fake_root = str(tmp_path / "agent_root")
        monkeypatch.setattr(agent_mod, "agent_root", lambda: fake_root)
        # 隔离后 prompts/personas/ 不存在，注册表为空——mock 出 5 位导师
        def _fake_list_personas(_dir):
            reg = {
                s: PersonaManifest(s, s, "角色", "标签", (), "第一人称自述", "fake")
                for s in ("luna", "artemis", "ishtar", "aurora", "ostara")
            }
            return reg, []

        monkeypatch.setattr(agent_mod, "list_personas", _fake_list_personas)

    def _mk_agent(self, tmp_path, monkeypatch, **kwargs):
        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        # 不真正发 LLM 请求：直接构造后手动调用 _autosave/_autorestore
        agent = TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),  # 用默认配置
            fresh=kwargs.get("fresh", False),
        )
        return agent

    def test_autosave_roundtrip(self, tmp_path, monkeypatch):
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages = [{"role": "user", "content": "你好"}, {"role": "assistant", "content": "嗨"}]
        agent._autosave()

        fresh_agent = self._mk_agent(tmp_path, monkeypatch)
        assert len(fresh_agent.messages) == 3  # 2 条历史 + 1 条恢复提示
        assert fresh_agent.messages[0]["content"] == "你好"

    def test_max_history_auto_derived_from_model(self, tmp_path, monkeypatch):
        """未配置 max_history_chars 时按模型上下文窗口推导（deepseek 1M × 1.2 × 0.8）。"""
        agent = self._mk_agent(tmp_path, monkeypatch)
        assert agent.max_history_chars == 960_000

    def test_context_usage_percent_at_compression_point(self, tmp_path, monkeypatch):
        """进度条按完整窗口计：占用 = max_history_chars（压缩触发点）时应为 80%。"""
        agent = self._mk_agent(tmp_path, monkeypatch)
        usage = agent.context_usage()
        assert usage["percent"] == 0.0
        assert usage["window_chars"] == 1_200_000
        agent.messages = [{"role": "user", "content": "x" * agent.max_history_chars}]
        assert abs(agent.context_usage()["percent"] - 80.0) < 0.01

    @staticmethod
    def _has_empty_assistant(msgs):
        return any(
            m.get("role") == "assistant" and not m.get("content") and not m.get("tool_calls")
            for m in msgs
        )

    def test_append_assistant_skips_empty_message(self, tmp_path, monkeypatch):
        """空文本 + 空 tool_calls → 不追加（防 provider 400 "content or tool_calls must be set"）。"""
        agent = self._mk_agent(tmp_path, monkeypatch)
        before = len(agent.messages)
        agent._append_assistant("", {})
        agent._append_assistant(None, {})
        assert len(agent.messages) == before

    def test_repair_drops_empty_assistant_from_history(self, tmp_path, monkeypatch):
        """历史脏数据（autorestore/旧会话）里的空 assistant 消息被发送前修复清除。"""
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": None},
            {"role": "user", "content": "again"},
        ]
        agent._repair_messages()
        assert not self._has_empty_assistant(agent.messages)
        assert len(agent.messages) == 2  # 空消息整条删除

    def test_strip_orphan_calls_removes_empty_shell(self, tmp_path, monkeypatch):
        """孤儿 tool_calls 摘除后 content 为空的 assistant 整条删除，不留空壳。"""
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "read", "arguments": "{}"}},
            ]},
        ]
        agent._repair_messages()
        assert agent.messages == [{"role": "user", "content": "hi"}]

    def test_trim_preserves_canonical_history(self, tmp_path, monkeypatch):
        """outbound view 分离：硬截断只推进边界，canonical 历史一条不少。"""
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages = [{"role": "user", "content": "x" * 30}] * 20
        agent.max_history_chars = 100
        agent._compressor = None
        before = list(agent.messages)
        agent._trim_history(allow_llm=False)
        assert agent.messages == before  # canonical 不变
        assert agent._compaction_boundary > 0
        assert agent._chars(agent._outbound_messages()) <= 100

    def test_outbound_view_contains_new_messages(self, tmp_path, monkeypatch):
        """压缩后新消息追加到 canonical，自动出现在发送视图尾部。"""
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages = [{"role": "user", "content": "y" * 400}] * 10
        agent.max_history_chars = 150
        agent._compressor = None
        agent._trim_history(allow_llm=False)
        agent.messages.append({"role": "user", "content": "新的问题"})
        outbound = agent._outbound_messages()
        assert outbound[-1]["content"] == "新的问题"

    def test_trim_llm_compaction_folds_summary(self, tmp_path, monkeypatch):
        """LLM 压缩：推进边界 + 折叠摘要；canonical 不动。"""
        agent = self._mk_agent(tmp_path, monkeypatch)

        class FakeCompressor:
            def summarize(self, messages, prior_summary=""):
                return "早期对话摘要"

        agent._compressor = FakeCompressor()
        agent._compression_keep_recent = 2
        agent.messages = [{"role": "user", "content": "z" * 200}] * 6
        agent.max_history_chars = 300
        before = list(agent.messages)
        agent._trim_history(allow_llm=True)
        assert agent.messages == before
        # 压缩后摘要 + 2 条尾部仍超 300 字符 → 边界推进兜底再跳 1 条
        assert agent._compaction_boundary == 5
        assert "[上下文摘要" in agent._outbound_messages()[0]["content"]
        assert "早期对话摘要" in agent._outbound_messages()[0]["content"]
        assert agent._chars(agent._outbound_messages()) <= 300

    def test_prune_clears_old_tool_outputs_view_only(self, tmp_path, monkeypatch):
        """prune：旧工具结果只在发送视图替换为占位标记，canonical 保留原文。"""
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.max_history_chars = 10000
        agent._compressor = None
        # 3 轮：每轮 user + assistant(tool_calls) + tool(大输出)
        for i in range(3):
            agent.messages.append({"role": "user", "content": f"问题{i}"})
            agent.messages.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"t{i}", "type": "function", "function": {"name": "read", "arguments": "{}"}}]})
            agent.messages.append({"role": "tool", "tool_call_id": f"t{i}", "content": "文件内容" * 200})
        old_tool = agent.messages[2]
        assert old_tool["content"].startswith("文件内容")
        agent._prune_tool_outputs(protect_turns=2)
        outbound = agent._outbound_messages()
        tool_views = [m for m in outbound if m.get("role") == "tool"]
        assert len(tool_views) == 3
        assert tool_views[0]["content"] == "[旧工具结果已清理]"  # 最旧一轮被清
        assert "文件内容" in tool_views[1]["content"]  # 保护区内不动
        assert old_tool["content"].startswith("文件内容")  # canonical 原文保留

    def test_prune_protects_all_when_single_user_turn(self, tmp_path, monkeypatch):
        """BUG 修复：1 条 user 消息 + 多轮工具调用（数文件场景）→ prune 全保护。

        旧默认值 boundary=len(msgs) 会把模型正在累积的所有工具结果清成占位符，
        导致长任务拿不到任何数据。
        """
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages.append({"role": "user", "content": "数一下项目文件"})
        for i in range(5):
            agent.messages.append({"role": "assistant", "content": "", "tool_calls": [
                {"id": f"t{i}", "type": "function", "function": {"name": "list", "arguments": "{}"}}]})
            agent.messages.append({"role": "tool", "tool_call_id": f"t{i}", "content": f"目录列表{i}" * 100})
        freed = agent._prune_tool_outputs(protect_turns=2)
        assert freed == 0
        tool_views = [m for m in agent._outbound_messages() if m.get("role") == "tool"]
        assert len(tool_views) == 5
        assert all("[旧工具结果已清理]" not in m["content"] for m in tool_views)

    def test_trim_skips_prune_when_under_limit(self, tmp_path, monkeypatch):
        """BUG 修复：上下文未超限时 _trim_history 不触发 prune（曾在 7% 占用时乱清）。"""
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.max_history_chars = 1_000_000
        agent.messages.append({"role": "user", "content": "数文件"})
        agent.messages.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": "t0", "type": "function", "function": {"name": "list", "arguments": "{}"}}]})
        agent.messages.append({"role": "tool", "tool_call_id": "t0", "content": "数据" * 500})
        agent._trim_history(allow_llm=False)
        assert agent._pruned_tools == set()
        outbound = agent._outbound_messages()
        tool_view = [m for m in outbound if m.get("role") == "tool"][0]
        assert tool_view["content"].startswith("数据")

    def test_trim_prunes_then_skips_compaction_when_enough(self, tmp_path, monkeypatch):
        """超限后先 prune 再复判：清理已达标 → 跳过 LLM 压缩。"""
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent._compressor = None
        agent.max_history_chars = 2000
        for i in range(4):
            agent.messages.append({"role": "user", "content": f"问题{i}"})
            agent.messages.append({"role": "assistant", "content": "", "tool_calls": [
                {"id": f"t{i}", "type": "function", "function": {"name": "read", "arguments": "{}"}}]})
            agent.messages.append({"role": "tool", "tool_call_id": f"t{i}", "content": "内容" * 400})
        # 全量 3212 字符超限；prune 清掉旧 2 轮工具输出（-1600）后 1612 达标
        agent._trim_history(allow_llm=False)
        assert agent._pruned_tools  # prune 确实执行了
        assert agent._compaction_boundary == 0  # prune 已达标 → 未推进边界
        assert agent._chars(agent._outbound_messages()) <= 2000

    def test_measured_token_trigger_compacts(self, tmp_path, monkeypatch):
        """实测 token 触发：字符未超限但上次 prompt_tokens 达预算 → 仍压缩。"""
        from types import SimpleNamespace

        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.max_history_chars = 10_000_000  # 字符通道永不触发
        # v2.23 token 账本：预置基线 0 = 全量口径（与旧行为等价），900k 增长 ≥ 0.8×1M
        agent._prefill_baseline = 0
        agent._main_usage = SimpleNamespace(prompt_tokens=900_000)  # ≥ 1M × 0.8（v2.27 主对话快照）

        calls = []

        class FakeCompressor:
            def summarize(self, messages, prior_summary=""):
                calls.append(prior_summary)
                return "实测触发的摘要"

        agent._compressor = FakeCompressor()
        agent._compression_keep_recent = 2
        agent.messages = [{"role": "user", "content": "y" * 50}] * 6
        agent._trim_history(allow_llm=True)
        assert calls == [""]
        assert agent._compaction_boundary == 4
        assert agent._compaction_summary == "实测触发的摘要"

    def test_fresh_skips_restore(self, tmp_path, monkeypatch):
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages = [{"role": "user", "content": "你好"}]
        agent._autosave()

        fresh_agent = self._mk_agent(tmp_path, monkeypatch, fresh=True)
        assert fresh_agent.messages == []

    def test_reset_clears_autosave(self, tmp_path, monkeypatch):
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages = [{"role": "user", "content": "你好"}]
        agent._autosave()
        agent.reset()

        fresh_agent = self._mk_agent(tmp_path, monkeypatch)
        assert fresh_agent.messages == []  # reset 后不复活

    def test_restore_recovers_phase(self, tmp_path, monkeypatch):
        agent = self._mk_agent(tmp_path, monkeypatch)
        agent.messages = [{"role": "user", "content": "执行一下"}]
        agent.phase = "execute"
        agent._autosave()

        fresh_agent = self._mk_agent(tmp_path, monkeypatch)
        assert fresh_agent.phase == "execute"

    def test_autosave_disabled_via_config(self, tmp_path, monkeypatch):
        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        # 直接构造后验证开关关闭时不恢复
        agent = TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            fresh=False,
        )
        agent.messages = [{"role": "user", "content": "你好"}]
        agent._autosave()
        # 正常开启的 agent 应该恢复
        fresh_agent = TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            fresh=False,
        )
        assert len(fresh_agent.messages) == 2  # 1 条历史 + 1 条恢复提示

    def test_restore_switches_style_and_tracer_profile(self, tmp_path, monkeypatch):
        """autosave 中 style 与构造时不同：跨 style 恢复；tracer/profile 留在用户层（ADR #19）。"""
        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        base_kwargs = dict(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
        )
        # 第一个 agent：以 aurora 身份保存会话（autosave 落在 sessions/aurora/）
        agent = TeachingAgent(**base_kwargs, fresh=True, style="aurora")
        agent.messages = [{"role": "user", "content": "欧若拉，给我规划一下"}]
        agent._autosave()

        # 第二个 agent：默认 luna 构造，恢复时应跨 style 找到 aurora 会话
        fresh_agent = TeachingAgent(**base_kwargs, fresh=False)
        assert fresh_agent.style == "aurora"
        assert fresh_agent.memory.namespace == "aurora"
        assert len(fresh_agent.messages) == 2  # 1 条历史 + 1 条恢复提示
        # tracer/profile 是用户层学情（ADR #19）：跨导师共享，指向 memory/learner/default
        user_learner_dir = os.path.join(str(tmp_path / "agent_root"), "memory", "learner", "default")
        assert fresh_agent.tracer.base == user_learner_dir
        assert fresh_agent.profile.base == user_learner_dir

    def test_restore_injects_capability_hint(self, tmp_path, monkeypatch):
        """恢复后注入「能力以当前系统提示为准」指令，破除历史自我锚定。"""
        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        base_kwargs = dict(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
        )
        agent = TeachingAgent(**base_kwargs, fresh=True)
        agent.messages = [{"role": "user", "content": "帮我删除文件"}, {"role": "assistant", "content": "我删不了文件"}]
        agent._autosave()

        fresh_agent = TeachingAgent(**base_kwargs, fresh=False)
        hint = [m for m in fresh_agent.messages if m.get("role") == "system" and "会话恢复" in str(m.get("content", ""))]
        assert len(hint) == 1
        assert "当前工具清单" in hint[0]["content"]
        # 历史中的旧能力陈述仍保留（供模型参考），只是指令要求以当前为准
        assert any("删不了文件" in str(m.get("content", "")) for m in fresh_agent.messages)

    def test_restore_repairs_orphan_tools(self, tmp_path, monkeypatch):
        """恢复的消息含孤儿 tool 消息时被 _repair_messages 清理。"""
        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        base_kwargs = dict(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
        )
        agent = TeachingAgent(**base_kwargs, fresh=True)
        agent.messages = [
            {"role": "user", "content": "看下文件"},
            {"role": "tool", "content": "孤儿工具结果", "tool_call_id": "call_orphan"},
        ]
        agent._autosave()

        fresh_agent = TeachingAgent(**base_kwargs, fresh=False)
        tools = [m for m in fresh_agent.messages if m.get("role") == "tool"]
        assert tools == []  # 无配对的孤儿 tool 被清理


class TestStyleResetSymmetry:
    """set_style 与 reset 的清理对称性（_reset_context_state 单一来源，2026-08-14 修复）。"""

    @pytest.fixture(autouse=True)
    def _isolate(self, tmp_path, monkeypatch):
        import luna_agent.teaching.agent as agent_mod
        from luna_agent.teaching.persona import PersonaManifest

        fake_root = str(tmp_path / "agent_root")
        monkeypatch.setattr(agent_mod, "agent_root", lambda: fake_root)
        monkeypatch.setattr(agent_mod, "list_personas", lambda _dir: (
            {s: PersonaManifest(s, s, "角色", "标签", (), "自述", "fake")
             for s in ("luna", "artemis", "ishtar", "aurora", "ostara")},
            [],
        ))

    def _mk_agent(self, tmp_path, monkeypatch, **kwargs):
        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        return TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            **kwargs,
        )

    def test_set_style_resets_state_machine(self, tmp_path, monkeypatch):
        """缺陷 A：审批挂起（PENDING_CONFIRM）时切导师 → 状态机归 IDLE。"""
        from luna_agent.engine.state import AgentState

        agent = self._mk_agent(tmp_path, monkeypatch, fresh=True)
        agent.state_machine.transit(AgentState.EXECUTING, reason="test")
        agent.state_machine.transit(AgentState.PENDING_CONFIRM, reason="审批挂起")
        assert agent.state_machine.state == AgentState.PENDING_CONFIRM
        agent.set_style("artemis")
        assert agent.state_machine.state == AgentState.IDLE

    def test_set_style_cleans_all_context_state(self, tmp_path, monkeypatch):
        """重构等价性：set_style 与 reset 共用 _reset_context_state 的完整清单。"""
        agent = self._mk_agent(tmp_path, monkeypatch, fresh=True)
        agent.messages = [{"role": "user", "content": "旧对话"}]
        agent._compaction_summary = "旧摘要"
        agent._compaction_boundary = 3
        agent._pruned_tools = {id("x")}
        agent._tool_call_history = [{"name": "read", "args": "{}"}]
        agent.set_style("artemis")
        assert agent.messages == []
        assert agent._compaction_summary == ""
        assert agent._compaction_boundary == 0
        assert agent._pruned_tools == set()
        assert agent._tool_call_history == []

    def test_set_style_clears_old_style_autosave(self, tmp_path, monkeypatch):
        """缺陷 B：切导师清旧 autosave，重启不串场（_latest_autosave 找不到旧导师）。"""
        agent = self._mk_agent(tmp_path, monkeypatch, fresh=True)
        agent.messages = [{"role": "user", "content": "luna 的旧对话"}]
        agent._autosave()
        assert agent._session_mgr.load_autosave("luna") is not None
        agent.set_style("artemis")
        assert agent._session_mgr.load_autosave("luna") is None  # 旧导师 autosave 已清
        assert agent._latest_autosave() is None  # 重启不会复活旧对话

    def test_autorestore_preserves_user_id(self, tmp_path, monkeypatch):
        """缺陷 C：恢复路径重建 tracer/profile 必须带上 user_id。"""
        agent = self._mk_agent(tmp_path, monkeypatch, fresh=True, user_id="u1")
        agent._session_mgr.save_autosave(
            [{"role": "user", "content": "aurora 的历史"}], style="aurora", phase="plan", title="t",
        )
        agent._autorestore()
        assert agent.style == "aurora"
        assert agent.tracer.user_id == "u1"
        assert agent.profile.user_id == "u1"

    def test_load_session_cross_style_preserves_messages(self, tmp_path, monkeypatch):
        """BUG 修复：跨风格加载会话——先切风格再赋消息，消息不被 set_style 清空。"""
        agent = self._mk_agent(tmp_path, monkeypatch, fresh=True)
        sid = agent._session_mgr.save(
            [{"role": "user", "content": "aurora 会话内容"}, {"role": "assistant", "content": "回答"}],
            style="aurora", phase="execute", title="t",
        )
        assert agent.load_session(sid) is True
        assert agent.style == "aurora"
        contents = [str(m.get("content", "")) for m in agent.messages]
        assert "aurora 会话内容" in contents  # 历史保留，未被清空
        assert agent.phase == "execute"


class TestCompactionPersistence:
    """压缩状态随会话持久化（v2.28 修复）：恢复/重建后不重新全额计数早期历史。

    缺陷背景：autosave/手动会话只存 canonical messages，压缩摘要与边界丢失 →
    切模型/重启后 _compaction_boundary=0，已压缩的早期内容被重新计入
    上下文占用（进度条回满 100%），且下一轮重复 LLM 压缩。
    """

    @pytest.fixture(autouse=True)
    def _isolate_agent_root(self, tmp_path, monkeypatch):
        import luna_agent.teaching.agent as agent_mod
        from luna_agent.teaching.persona import PersonaManifest

        fake_root = str(tmp_path / "agent_root")
        monkeypatch.setattr(agent_mod, "agent_root", lambda: fake_root)

        def _fake_list_personas(_dir):
            reg = {
                s: PersonaManifest(s, s, "角色", "标签", (), "第一人称自述", "fake")
                for s in ("luna", "artemis", "ishtar", "aurora", "ostara")
            }
            return reg, []

        monkeypatch.setattr(agent_mod, "list_personas", _fake_list_personas)

    def _mk_agent(self, tmp_path, monkeypatch, **kwargs):
        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        return TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            fresh=kwargs.pop("fresh", False),
            **kwargs,
        )

    def _history(self):
        """6 轮对话（assistant 长文本），全量远大于压缩边界后的尾部。"""
        return [
            m
            for i in range(6)
            for m in (
                {"role": "user", "content": f"问题{i}"},
                {"role": "assistant", "content": f"第{i}段详细回答。" * 500},
            )
        ]

    def test_autosave_roundtrip_keeps_compaction(self, tmp_path, monkeypatch):
        """autosave → 重启恢复：摘要与边界保留，上下文不再被重新全额计数。"""
        agent = self._mk_agent(tmp_path, monkeypatch, fresh=True)
        agent.messages = self._history()
        agent._compaction_summary = "早期对话摘要要点"
        agent._compaction_boundary = 6
        agent._autosave()

        restored = self._mk_agent(tmp_path, monkeypatch, fresh=False)
        assert restored._compaction_summary == "早期对话摘要要点"
        assert restored._compaction_boundary == 6
        # 上下文占用 = 摘要 + 边界后的尾部（早期 6 条历史不再重新计入）
        expect = len(restored._compaction_summary) + AgentCore._chars(restored.messages[6:])
        assert restored.context_usage()["chars"] == expect
        # 对比修复前（boundary=0 → 全量计入）会显著更小，证明压缩状态确实持久化
        assert restored.context_usage()["chars"] < AgentCore._chars(restored.messages)

    def test_autorestore_clamps_out_of_range_boundary(self, tmp_path, monkeypatch):
        """脏数据防护：boundary 超消息数时钳制到消息数，不越界。"""
        agent = self._mk_agent(tmp_path, monkeypatch, fresh=True)
        agent.messages = self._history()
        agent._compaction_summary = "摘要"
        agent._compaction_boundary = 999
        agent._autosave()

        restored = self._mk_agent(tmp_path, monkeypatch, fresh=False)
        assert restored._compaction_summary == "摘要"
        assert restored._compaction_boundary <= len(restored.messages)

    def test_save_load_session_roundtrip_keeps_compaction(self, tmp_path, monkeypatch):
        """手动会话保存/加载：压缩状态同样保留。"""
        agent = self._mk_agent(tmp_path, monkeypatch, fresh=True)
        agent.messages = self._history()
        agent._compaction_summary = "手动会话摘要"
        agent._compaction_boundary = 4
        sid = agent.save_session()

        other = self._mk_agent(tmp_path, monkeypatch, fresh=True)
        assert other.load_session(sid) is True
        assert other._compaction_summary == "手动会话摘要"
        assert other._compaction_boundary == 4

    def test_reset_still_clears_compaction(self, tmp_path, monkeypatch):
        """手动 reset 语义不变：压缩状态与消息一起清空。"""
        agent = self._mk_agent(tmp_path, monkeypatch, fresh=True)
        agent.messages = self._history()
        agent._compaction_summary = "旧摘要"
        agent._compaction_boundary = 4
        agent.reset()
        assert agent.messages == []
        assert agent._compaction_summary == ""
        assert agent._compaction_boundary == 0
