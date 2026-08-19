"""v2.14 执行层工具白名单 + quiz 复习状态键归一化 回归测试。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.teaching.agent as agent_mod  # noqa: E402
import luna_agent.teaching.tools as tools_mod  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_agent_root(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))


def _mk_agent(tmp_path, monkeypatch, **kwargs):
    from luna_agent.teaching.agent import TeachingAgent

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    return TeachingAgent(
        project_root=str(tmp_path / "proj"),
        config_path=str(tmp_path / "nonexistent.yaml"),
        **kwargs,
    )


class TestExecuteToolWhitelist:
    """执行层防线：plan 只读阶段 / manifest 白名单之外的调用必须被拒。"""

    def test_plan_phase_rejects_write_tool(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True, phase="plan")
        assert agent.phase == "plan" and agent.tools_enabled
        result = agent._execute_tool("write", {"path": "a.md", "content": "x"})
        assert "当前不可用" in result
        assert not (tmp_path / "proj" / "a.md").exists()

    def test_plan_phase_allows_readonly_tool(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True, phase="plan")
        (tmp_path / "proj").mkdir(parents=True)
        f = tmp_path / "proj" / "note.txt"
        f.write_text("hello", encoding="utf-8")
        result = agent._execute_tool("read", {"path": "note.txt"})
        assert "hello" in result

    def test_execute_phase_allows_write(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True, phase="execute")
        result = agent._execute_tool("write", {"path": "a.md", "content": "内容"})
        assert "内容" not in result  # write 返回结果提示，不返回文件内容
        assert (tmp_path / "proj" / "a.md").is_file()

    def test_tools_disabled_guard_skipped(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        agent.enable_tools(False)
        result = agent._execute_tool("read", {"path": "x"})
        assert "当前不可用" not in result  # 工具关闭模式不拦（纯文本兜底路径）


class TestQuizReviewStateKey:
    """complete 带前缀主题的状态键归一化——复习间隔必须可推进。"""

    def _mk_ctx(self, tmp_path):
        from luna_agent.teaching.learner_store import LearnerStore

        store = LearnerStore(str(tmp_path), user_id="alice")
        store.append_wrong("英语-时态", "题目……")
        return store

    def test_complete_with_quiz_wrong_prefix_normalizes(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        store = self._mk_ctx(tmp_path)
        tools = {t.name: t for t in make_tools(str(tmp_path), learner_store=store)}
        result = tools["quiz_review"].handler({"action": "complete", "topic": "quiz-wrong-英语-时态"})
        assert "已更新" in result
        state = store.load_json("quiz-review-state.json")
        # 归一化：写入的是裸主题键（带前缀会形成两套键，check 永不推进间隔）
        assert "英语-时态" in state
        assert "quiz-wrong-英语-时态" not in state
        assert state["英语-时态"]["review_count"] == 1

    def test_complete_plain_topic_unchanged(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        store = self._mk_ctx(tmp_path)
        tools = {t.name: t for t in make_tools(str(tmp_path), learner_store=store)}
        tools["quiz_review"].handler({"action": "complete", "topic": "英语-时态"})
        state = store.load_json("quiz-review-state.json")
        assert "英语-时态" in state and state["英语-时态"]["review_count"] == 1
