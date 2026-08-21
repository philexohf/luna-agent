"""引擎能力吸收测试（v2.23）：中断标记 / token 账本 / Turn 恢复接续 / Steer 注入。

对齐 Codex 主循环机制：中断对模型可见、prefill 基线压缩触发、恢复接续、
pending-input 采样边界注入。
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


def _delta(**kw):
    return SimpleNamespace(**kw)


def _chunk(delta):
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


class TestInterruptMarker:
    """机制 1：中断标记（模型可见，幂等）。"""

    def test_cancel_during_stream_marks_interrupted(self, tmp_path, monkeypatch):
        """运行中取消 → 历史写入 [对话中断] system 消息。"""
        import threading

        from luna_agent.teaching.agent import TeachingAgent
        from luna_agent.engine.llm import LLMConfig, LLMClient

        agent = _mk_agent(tmp_path, monkeypatch)
        cancel = threading.Event()

        def gen():
            yield _chunk(_delta(content="开始回答", reasoning_content=None, tool_calls=None))
            cancel.set()  # 流中置位取消
            yield _chunk(_delta(content="后续", reasoning_content=None, tool_calls=None))

        llm = Mock()
        llm.chat_stream = Mock(side_effect=lambda messages, tools=None: gen())
        llm.last_usage = None
        agent.llm = llm
        agent.chat("问题", cancel_event=cancel)
        assert any(str(m.get("content", "")).startswith("[对话中断]")
                   for m in agent.messages if m["role"] == "system")

    def test_mark_interrupted_idempotent(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch)
        agent._mark_interrupted()
        agent._mark_interrupted()
        marked = [m for m in agent.messages
                  if str(m.get("content", "")).startswith("[对话中断]")]
        assert len(marked) == 1


class TestTokenLedger:
    """机制 3：token 账本（prefill 基线 + 增量口径）。"""

    def _agent(self, tmp_path, monkeypatch, context_tokens=1000):
        agent = _mk_agent(tmp_path, monkeypatch)
        route = SimpleNamespace(context_tokens=context_tokens)
        agent.llm.config.resolve_route = Mock(return_value=route)
        return agent

    def test_first_request_records_baseline_no_trigger(self, tmp_path, monkeypatch):
        agent = self._agent(tmp_path, monkeypatch)
        agent.llm.last_usage = SimpleNamespace(prompt_tokens=500)
        assert agent._token_budget_exceeded() is False
        assert agent._prefill_baseline == 500

    def test_growth_over_budget_triggers(self, tmp_path, monkeypatch):
        agent = self._agent(tmp_path, monkeypatch)
        agent._prefill_baseline = 500
        agent.llm.last_usage = SimpleNamespace(prompt_tokens=905)  # 增长 405 >= 400(0.8*500)
        assert agent._token_budget_exceeded() is True

    def test_growth_under_budget_no_trigger(self, tmp_path, monkeypatch):
        agent = self._agent(tmp_path, monkeypatch)
        agent._prefill_baseline = 500
        agent.llm.last_usage = SimpleNamespace(prompt_tokens=800)  # 增长 300 < 400
        assert agent._token_budget_exceeded() is False

    def test_baseline_excludes_fixed_overhead(self, tmp_path, monkeypatch):
        """大上下文模型：系统提示占 40% 窗口时不因固定开销误触发。"""
        agent = self._agent(tmp_path, monkeypatch, context_tokens=1000)
        agent._prefill_baseline = 400  # 系统+工具 schema 固定开销
        agent.llm.last_usage = SimpleNamespace(prompt_tokens=600)  # 对话增长 200/600 可用
        assert agent._token_budget_exceeded() is False


class TestTurnResume:
    """机制 4：Turn 恢复接续提示（尾部中断标记 → 接续）。"""

    def _autorestore_with(self, tmp_path, monkeypatch, messages):
        agent = _mk_agent(tmp_path, monkeypatch)
        mgr = Mock()
        mgr.load_autosave = Mock(return_value={"messages": messages, "phase": "execute"})
        agent._session_mgr = mgr
        agent._autorestore()
        return agent

    def test_interrupted_tail_adds_resume_hint(self, tmp_path, monkeypatch):
        messages = [
            {"role": "user", "content": "帮我看看这段代码"},
            {"role": "assistant", "content": "好的，正在分析……"},
            {"role": "system", "content": "[对话中断] 上一轮响应被中断。"},
        ]
        agent = self._autorestore_with(tmp_path, monkeypatch, messages)
        assert any(str(m.get("content", "")).startswith("[会话接续")
                   for m in agent.messages if m["role"] == "system")

    def test_normal_tail_no_resume_hint(self, tmp_path, monkeypatch):
        messages = [
            {"role": "user", "content": "帮我看看这段代码"},
            {"role": "assistant", "content": "已分析完成"},
        ]
        agent = self._autorestore_with(tmp_path, monkeypatch, messages)
        assert not any(str(m.get("content", "")).startswith("[会话接续")
                       for m in agent.messages if m["role"] == "system")


class TestSteer:
    """机制 2：Steer 注入（pending 队列 + 采样边界 drain）。"""

    def test_steer_queue_and_drain_order(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch)
        assert agent.steer_input("第一条") is True
        assert agent.steer_input("第二条") is True
        agent._drain_pending_inputs()
        users = [m["content"] for m in agent.messages if m["role"] == "user"]
        assert users == ["第一条", "第二条"]  # 先入先出顺序保持

    def test_drain_clears_queue(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch)
        agent.steer_input("消息")
        agent._drain_pending_inputs()
        assert agent._pending_inputs == []

    def test_turn_active_lifecycle(self, tmp_path, monkeypatch):
        """chat 运行中 is_turn_active True，结束后 False。"""
        agent = _mk_agent(tmp_path, monkeypatch)
        seen_inside: list[bool] = []

        def gen():
            seen_inside.append(agent.is_turn_active())
            yield _chunk(_delta(content="完成", reasoning_content=None, tool_calls=None))

        llm = Mock()
        llm.chat_stream = Mock(side_effect=lambda messages, tools=None: gen())
        llm.last_usage = None
        agent.llm = llm
        assert agent.is_turn_active() is False
        agent.chat("问题")
        assert seen_inside == [True]
        assert agent.is_turn_active() is False


class TestSteerEndpoint:
    """server /api/steer：活跃注入 / 无活跃回退 / 阻塞期回退。"""

    def _fake(self):
        fake = Mock()
        fake.is_turn_active = Mock(return_value=True)
        fake.steer_input = Mock(return_value=True)
        fake._audit = Mock()
        fake._audit.record = Mock()
        return fake

    def _patch(self, monkeypatch, fake, tmp_path):
        import luna_agent.server as server_mod
        from pathlib import Path

        monkeypatch.setattr(server_mod, "get_agent", lambda: fake)
        monkeypatch.setattr(server_mod, "_pending_asks", {})
        monkeypatch.setattr(server_mod, "_pending_confirms", {})
        monkeypatch.setattr(server_mod, "_upload_config", lambda: {"enabled": True, "max_excerpt_chars": 2000})
        monkeypatch.setattr(server_mod, "_uploads_dir", lambda: str(tmp_path / "uploads"))
        (tmp_path / "uploads").mkdir(exist_ok=True)
        return server_mod

    def test_steer_active_turn_injects(self, monkeypatch, tmp_path):
        fake = self._fake()
        server_mod = self._patch(monkeypatch, fake, tmp_path)
        resp = server_mod.steer(server_mod.ChatRequest(message="继续别停"), None)
        assert resp["ok"] is True and resp["steered"] is True
        fake.steer_input.assert_called_once()

    def test_steer_no_active_turn_rejects(self, monkeypatch, tmp_path):
        fake = self._fake()
        fake.is_turn_active = Mock(return_value=False)
        server_mod = self._patch(monkeypatch, fake, tmp_path)
        resp = server_mod.steer(server_mod.ChatRequest(message="继续"), None)
        assert resp["steered"] is False
        fake.steer_input.assert_not_called()

    def test_steer_blocked_prompt_rejects(self, monkeypatch, tmp_path):
        """pending ask/confirm 阻塞期：保持旧语义（不注入，前端回退新轮）。"""
        fake = self._fake()
        server_mod = self._patch(monkeypatch, fake, tmp_path)
        monkeypatch.setattr(server_mod, "_pending_asks", {"ask1": {}})
        resp = server_mod.steer(server_mod.ChatRequest(message="继续"), None)
        assert resp["steered"] is False
        fake.steer_input.assert_not_called()
