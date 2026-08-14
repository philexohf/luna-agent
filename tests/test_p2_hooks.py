"""P2 主循环 hook 测试 — 扩展点注册 / 默认策略等价 / 异常隔离。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.core.agent as agent_mod  # noqa: E402
from luna_agent.core.tools import Tool  # noqa: E402


def _delta(**kw):
    return SimpleNamespace(**kw)


def _chunk(delta):
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


def _tool_call_chunk(name, args_json, idx=0):
    tc = SimpleNamespace(index=idx, id=f"call_{idx}", function=SimpleNamespace(name=name, arguments=args_json))
    return _chunk(_delta(content=None, reasoning_content=None, tool_calls=[tc]))


def _text_chunk(text):
    return _chunk(_delta(content=text, reasoning_content=None, tool_calls=None))


class ScriptedLLM:
    def __init__(self, script):
        self.script = script
        self.calls = 0
        self.sent: list[list[dict]] = []
        self.last_usage = None

    def chat_stream(self, messages, tools=None):
        self.sent.append(list(messages))
        i = self.calls
        self.calls += 1
        step = self.script[i]
        if isinstance(step, Exception):
            raise step
        return iter(step)


@pytest.fixture(autouse=True)
def _isolate_agent_root(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))


def _mk_agent(tmp_path, monkeypatch, **kwargs):
    from luna_agent.core.agent import TeachingAgent

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    agent = TeachingAgent(
        project_root=str(tmp_path / "proj"),
        config_path=str(tmp_path / "nonexistent.yaml"),
        **kwargs,
    )
    agent._chat_lock.release() if False else None
    return agent


def _mk_read_agent(tmp_path, monkeypatch, handler=None):
    agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
    tool = Tool(
        name="read", description="读文件",
        parameters={"path": {"type": "string"}},
        handler=handler or (lambda a: "内容"),
        readonly=True,
    )
    agent.tool_map = {"read": tool}
    agent._all_tools = [tool]
    return agent


class TestHookExtensionPoints:
    def test_pre_hook_injects_correction_before_next_request(self, tmp_path, monkeypatch):
        agent = _mk_read_agent(tmp_path, monkeypatch)
        agent.add_step_hook("pre", lambda turn_idx: f"pre-hook 提示（第 {turn_idx + 1} 步）")
        agent.max_turns = 10
        llm = ScriptedLLM([
            [_tool_call_chunk("read", '{"path": "a.py"}')],
            [_text_chunk("完成")],
        ])
        agent.llm = llm
        result = agent.chat("读一下")
        assert result == "完成"
        # pre hook 每步请求前触发：第二个请求里必须含「第 2 步」的纠正
        second = llm.sent[1]
        injected = [m for m in second if m.get("role") == "system" and "pre-hook 提示" in str(m.get("content", ""))]
        assert any("第 2 步" in m["content"] for m in injected)

    def test_post_hook_fires_after_tool_step(self, tmp_path, monkeypatch):
        """post hook 在每次执行了工具的 step 后触发（纯文本步不触发——策略只需工具步）。"""
        agent = _mk_read_agent(tmp_path, monkeypatch)
        captured = []
        agent.add_step_hook("post", lambda step, turn_idx: captured.append((step.text, step.run_failure, turn_idx)))
        llm = ScriptedLLM([
            [_tool_call_chunk("read", '{"path": "a.py"}')],
            [_text_chunk("done")],
        ])
        agent.llm = llm
        agent.chat("读")
        assert captured == [("", None, 0)]  # 仅工具步触发

    def test_hook_exception_does_not_break_loop(self, tmp_path, monkeypatch):
        agent = _mk_read_agent(tmp_path, monkeypatch)

        def bad_hook(_step, _turn):
            raise RuntimeError("hook 内部异常")

        agent.add_step_hook("post", bad_hook)
        agent.add_step_hook("pre", lambda _t: 1 / 0)
        llm = ScriptedLLM([
            [_tool_call_chunk("read", '{"path": "a.py"}')],
            [_text_chunk("完成")],
        ])
        agent.llm = llm
        assert agent.chat("读") == "完成"  # 异常隔离，主循环不受影响

    def test_unknown_hook_phase_rejected(self, tmp_path, monkeypatch):
        agent = _mk_read_agent(tmp_path, monkeypatch)
        with pytest.raises(ValueError, match="pre / post"):
            agent.add_step_hook("mid", lambda: None)


class TestDefaultHooks:
    def test_reflect_hook_appends_self_check(self, tmp_path, monkeypatch):
        """默认 post hook：reflect_frequency=always + execute 阶段 → 自检消息注入。"""
        agent = _mk_read_agent(tmp_path, monkeypatch)
        agent.phase = "execute"
        agent.reflect_enabled = True
        agent.reflect_frequency = "always"
        llm = ScriptedLLM([
            [_tool_call_chunk("read", '{"path": "a.py"}')],
            [_text_chunk("讲完了")],
        ])
        agent.llm = llm
        agent.chat("讲一下")
        assert any("执行自检" in str(m.get("content", "")) for m in agent.messages)

    def test_rollback_hook_undoes_edit_on_run_failure(self, tmp_path, monkeypatch):
        """默认 post hook：edit 后 run 失败 → 快照回滚 + 回滚说明注入。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        edit_tool = Tool(name="edit", description="改文件",
                         parameters={"path": {"type": "string"}}, handler=lambda a: "已修改")
        run_tool = Tool(name="run", description="跑命令",
                        parameters={"command": {"type": "string"}}, handler=lambda a: "[run-failed] 测试失败")
        agent.tool_map = {"edit": edit_tool, "run": run_tool}
        agent._all_tools = [edit_tool, run_tool]
        agent.phase = "execute"
        agent.reflect_enabled = False  # 隔离 reflect 噪音
        undone = []
        agent.snapshot.undo_last_edit = lambda rel: (undone.append(rel) or True)

        edit_chunk = _tool_call_chunk("edit", '{"path": "main.py"}', idx=0)
        run_chunk = _tool_call_chunk("run", '{"command": "pytest"}', idx=1)
        edit_delta = edit_chunk.choices[0].delta
        run_delta = run_chunk.choices[0].delta
        combined = _chunk(_delta(
            content=None, reasoning_content=None,
            tool_calls=[edit_delta.tool_calls[0], run_delta.tool_calls[0]],
        ))
        llm = ScriptedLLM([
            [combined],
            [_text_chunk("已回滚重分析")],
        ])
        agent.llm = llm
        agent.max_turns = 10
        result = agent.chat("改并测")
        assert "已回滚重分析" in result
        assert undone == ["main.py"]
        assert any("自动回滚" in str(m.get("content", "")) for m in agent.messages)
