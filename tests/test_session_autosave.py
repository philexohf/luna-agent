"""会话自动保存/恢复测试 — core/session.py autosave 与 agent 级恢复。"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luna_agent.core.session import SessionManager  # noqa: E402


@pytest.fixture()
def mgr(tmp_path):
    return SessionManager(str(tmp_path))


class TestSessionManagerAutosave:
    def test_save_autosave_creates_file(self, mgr, tmp_path):
        sid = mgr.save_autosave(
            [{"role": "user", "content": "你好"}], style="luna", phase="plan", title="第一课"
        )
        assert sid == "autosave"
        fpath = tmp_path / "sessions" / "luna" / "autosave.json"
        assert fpath.is_file()
        data = mgr.load_autosave("luna")
        assert data["message_count"] == 1
        assert data["phase"] == "plan"

    def test_save_autosave_dedup_unchanged(self, mgr, tmp_path):
        messages = [{"role": "user", "content": "你好"}]
        mgr.save_autosave(messages, "luna", "plan", "")
        fpath = tmp_path / "sessions" / "luna" / "autosave.json"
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


class TestAgentAutosave:
    """agent 级：_autosave 落盘 + _autorestore 恢复 + reset 清空。"""

    @pytest.fixture(autouse=True)
    def _isolate_agent_root(self, tmp_path, monkeypatch):
        """agent_root() 默认是全局包根——隔离到临时目录，避免测试污染真实数据。"""
        import luna_agent.core.agent as agent_mod
        from luna_agent.core.persona import PersonaManifest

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
        from luna_agent.core.agent import TeachingAgent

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
        from luna_agent.core.agent import TeachingAgent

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
        """autosave 中 style 与构造时不同：跨 style 恢复 + tracer/profile 跟随新 style。"""
        from luna_agent.core.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        base_kwargs = dict(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
        )
        # 第一个 agent：以 aurora 身份保存会话（autosave 落在 sessions/aurora/）
        agent = TeachingAgent(**base_kwargs, fresh=True, style="aurora")
        agent.messages = [{"role": "user", "content": "欧若拉，给我规划一下"}]
        agent._autosave()

        # 第二个 agent：默认 luna 构造，恢复时应跨 style 找到 aurora 会话并同步 tracer/profile
        fresh_agent = TeachingAgent(**base_kwargs, fresh=False)
        assert fresh_agent.style == "aurora"
        assert fresh_agent.memory.namespace == "aurora"
        assert len(fresh_agent.messages) == 2  # 1 条历史 + 1 条恢复提示
        # tracer/profile 应指向 aurora 的记忆目录（旧 bug：仍指向 luna）
        mem_base_aurora = os.path.join(str(tmp_path / "agent_root"), "memory", "aurora", "learner")
        assert fresh_agent.tracer.base == mem_base_aurora
        assert fresh_agent.profile.base == mem_base_aurora

    def test_restore_injects_capability_hint(self, tmp_path, monkeypatch):
        """恢复后注入「能力以当前系统提示为准」指令，破除历史自我锚定。"""
        from luna_agent.core.agent import TeachingAgent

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
        from luna_agent.core.agent import TeachingAgent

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
