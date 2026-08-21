"""引擎通用澄清协议测试（v2.22，elicitation 思想）——工具信息不足时主动提问而非瞎猜。"""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.engine.safety import SafetyPolicy  # noqa: E402
from luna_agent.engine.tools import make_engine_tools  # noqa: E402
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


class TestRequestClarification:
    def test_returns_answer_via_callback(self, tmp_path, monkeypatch):
        """注入回调（web=SSE 弹卡 / CLI=stdin）→ 返回用户回答。"""
        agent = _mk_agent(tmp_path, monkeypatch)
        agent._ask_callback = Mock(return_value={"answer": "读取 config.yaml"})
        out = agent.request_clarification("要读取哪个文件？", ["config.yaml", "README.md"])
        assert out == "读取 config.yaml"
        agent._ask_callback.assert_called_once_with("要读取哪个文件？", ["config.yaml", "README.md"], False, False)

    def test_no_channel_returns_empty(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch)
        agent._ask_callback = None
        assert agent.request_clarification("要执行什么命令？") == ""

    def test_callback_failure_degrades(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch)
        agent._ask_callback = Mock(side_effect=RuntimeError("通道异常"))
        assert agent.request_clarification("问题") == ""  # 降级不阻断


class TestToolClarify:
    def _tools(self, clarify=None):
        return make_engine_tools(str(Path(__file__).resolve().parent.parent),
                                 policy=SafetyPolicy(), clarify=clarify)

    def test_run_empty_command_clarifies(self):
        """run 缺命令 → 主动澄清并执行澄清得到的命令。"""
        asked: list[str] = []
        tools = self._tools(clarify=lambda q, o=None: (asked.append(q) or "echo hi"))
        run = next(t for t in tools if t.name == "run")
        out = run.handler({"timeout": 5})
        assert asked and "执行什么命令" in asked[0]
        assert "hi" in out

    def test_run_empty_command_no_clarify_errors(self):
        """无澄清通道 → 保持原参数错误行为。"""
        tools = self._tools()
        run = next(t for t in tools if t.name == "run")
        out = run.handler({})
        assert "参数错误" in out

    def test_read_empty_path_clarifies(self):
        """read 缺路径 → 主动澄清路径。"""
        asked: list[str] = []
        tools = self._tools(clarify=lambda q, o=None: (asked.append(q) or "config.yaml"))
        read = next(t for t in tools if t.name == "read")
        out = read.handler({})
        assert asked and "哪个文件" in asked[0]
        # 澄清路径后继续原逻辑（config.yaml 不存在 → 明确报错，证明走了澄清路径）
        assert "config.yaml" in out

    def test_read_has_path_no_clarify(self):
        """已给路径 → 不澄清，直接执行。"""
        asked: list[str] = []
        tools = self._tools(clarify=lambda q, o=None: (asked.append(q) or ""))
        read = next(t for t in tools if t.name == "read")
        out = read.handler({"path": "不存在的文件.txt"})
        assert not asked
        assert "文件不存在" in out
