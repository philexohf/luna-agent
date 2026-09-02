"""P2 主循环 hook 测试 — 扩展点注册 / 默认策略等价 / 异常隔离。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.teaching.agent as agent_mod  # noqa: E402
from luna_agent.teaching.tools import Tool  # noqa: E402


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
    from luna_agent.teaching.agent import TeachingAgent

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


class TestHotPlug:
    """P2+ 热插拔：命名注册表 + 运行时增删（add/remove，同名替换）。"""

    def test_named_hook_replace_and_remove(self, tmp_path, monkeypatch):
        agent = _mk_read_agent(tmp_path, monkeypatch)
        calls = []

        def h1(_turn):
            calls.append("h1")
            return None

        def h2(_turn):
            calls.append("h2")
            return None

        agent.add_step_hook("pre", h1, name="my-hook")
        agent.add_step_hook("pre", h2, name="my-hook")  # 同名替换
        assert len(agent._step_hooks_pre) == 1
        llm = ScriptedLLM([[_text_chunk("ok")], [_text_chunk("ok2")]])
        agent.llm = llm
        agent.chat("hi")
        assert calls == ["h2"]  # 只有替换后的 hook 生效

        assert agent.remove_step_hook("pre", "my-hook") is True
        assert agent.remove_step_hook("pre", "my-hook") is False  # 二次移除返回 False
        calls.clear()
        agent.chat("again")
        assert calls == []  # 卸载后不再触发

    def test_tool_hook_pre_veto_and_remove(self, tmp_path, monkeypatch):
        agent = _mk_read_agent(tmp_path, monkeypatch)

        def block(name, args):
            return f"禁止调用 {name}"

        agent.add_tool_hook("pre", block, name="block-read")
        result = agent._execute_tool("read", {"path": "a.py"})
        assert result == "禁止调用 read"  # veto：工具未执行

        assert agent.remove_tool_hook("pre", "block-read") is True
        result2 = agent._execute_tool("read", {"path": "a.py"})
        assert result2 == "内容"  # 卸载后正常执行

    def test_tool_hook_post_receives_result(self, tmp_path, monkeypatch):
        agent = _mk_read_agent(tmp_path, monkeypatch)
        captured = []

        def cap(name, args, result):
            captured.append((name, args.get("path"), result))

        agent.add_tool_hook("post", cap, name="capture")
        agent._execute_tool("read", {"path": "b.py"})
        assert captured == [("read", "b.py", "内容")]

    def test_default_name_from_function(self, tmp_path, monkeypatch):
        agent = _mk_read_agent(tmp_path, monkeypatch)

        def my_strategy(_turn):
            return None

        agent.add_step_hook("pre", my_strategy)  # 无 name → 用函数名
        assert "my_strategy" in agent._step_hooks_pre
        assert agent.remove_step_hook("pre", "my_strategy") is True


class TestHotPlugHardening:
    """评审加固：迭代期热插拔快照 / 内置保留键 / 匿名自动编号 / 多纠正合并。"""

    def test_self_removing_hook_no_crash(self, tmp_path, monkeypatch):
        """P1 回归：迭代期间 hook 自删（无快照时 RuntimeError: dictionary changed size）。"""
        agent = _mk_read_agent(tmp_path, monkeypatch)
        calls = []

        def self_removing(_turn):
            calls.append("ran")
            agent.remove_step_hook("pre", "self-removing")
            return None

        agent.add_step_hook("pre", self_removing, name="self-removing")
        llm = ScriptedLLM([[_text_chunk("ok")]])
        agent.llm = llm
        assert agent.chat("hi") == "ok"  # 不崩溃
        assert calls == ["ran"]  # 快照内本次仍执行一次

    def test_protected_names_rejected(self, tmp_path, monkeypatch):
        agent = _mk_read_agent(tmp_path, monkeypatch)
        with pytest.raises(ValueError, match="受保护"):
            agent.add_step_hook("post", lambda s, t: None, name="rollback")
        with pytest.raises(ValueError, match="受保护"):
            agent.add_step_hook("post", lambda s, t: None, name="reflect")
        with pytest.raises(ValueError, match="受保护"):
            agent.add_tool_hook("post", lambda n, a, r: None, name="audit")
        with pytest.raises(ValueError, match="受保护"):
            agent.remove_step_hook("post", "reflect")
        with pytest.raises(ValueError, match="受保护"):
            agent.remove_tool_hook("post", "audit")
        # 内置 hook 未被破坏（v2.26：audit 改走事件通道，不再挂 _tool_hooks_post——
        # "audit" 保留键语义由 _PROTECTED_HOOK_NAMES 保护，remove 仍被拒）
        assert "reflect" in agent._step_hooks_post and "rollback" in agent._step_hooks_post
        assert "audit" not in agent._tool_hooks_post

    def test_anonymous_hooks_auto_numbered(self, tmp_path, monkeypatch):
        """匿名 lambda 的 __name__ 是 '<lambda>'——自动编号，多次注册不互相覆盖。"""
        agent = _mk_read_agent(tmp_path, monkeypatch)
        agent.add_step_hook("pre", lambda _t: None)
        agent.add_step_hook("pre", lambda _t: None)
        assert len(agent._step_hooks_pre) == 2
        assert list(agent._step_hooks_pre) == ["hook-0", "hook-1"]

    def test_multiple_corrections_merged_into_one_message(self, tmp_path, monkeypatch):
        """多 pre hook 纠正合并为一条 system 消息，防上下文累积膨胀。"""
        agent = _mk_read_agent(tmp_path, monkeypatch)
        agent.add_step_hook("pre", lambda _t: "纠正A", name="a")
        agent.add_step_hook("pre", lambda _t: "纠正B", name="b")
        llm = ScriptedLLM([[_text_chunk("ok")]])
        agent.llm = llm
        agent.chat("hi")
        sent = llm.sent[0]
        merged = [m for m in sent if m.get("role") == "system" and "纠正A" in str(m.get("content", ""))]
        assert len(merged) == 1
        assert "纠正B" in merged[0]["content"]  # 两条合并在同一条消息里


class TestDisposer:
    """add_* 返回 disposer（对齐 dsh「register 返回 disposer」）：作用域自动回卷的组合单元。"""

    def test_step_disposer_removes_and_is_idempotent(self, tmp_path, monkeypatch):
        agent = _mk_read_agent(tmp_path, monkeypatch)
        d = agent.add_step_hook("pre", lambda _t: None, name="x")
        assert "x" in agent._step_hooks_pre
        assert d() is True
        assert "x" not in agent._step_hooks_pre
        assert d() is False  # 幂等：二次调用返回 False

    def test_disposer_works_for_auto_numbered_anonymous(self, tmp_path, monkeypatch):
        agent = _mk_read_agent(tmp_path, monkeypatch)
        d = agent.add_step_hook("pre", lambda _t: None)  # 匿名 → hook-0
        assert list(agent._step_hooks_pre) == ["hook-0"]
        assert d() is True
        assert agent._step_hooks_pre == {}

    def test_stale_disposer_noop_after_replace(self, tmp_path, monkeypatch):
        """同名替换后旧 disposer 退化为 no-op——不误删新 hook。"""
        agent = _mk_read_agent(tmp_path, monkeypatch)

        def f1(_t):
            return None

        def f2(_t):
            return None

        d1 = agent.add_step_hook("pre", f1, name="x")
        agent.add_step_hook("pre", f2, name="x")  # 替换
        assert d1() is False  # 旧 disposer 失效
        assert agent._step_hooks_pre["x"] is f2  # 新 hook 未被误删

    def test_disposer_chain_as_scope_seed(self, tmp_path, monkeypatch):
        """组合多个 disposer = 未来作用域自动回卷的最小实现（当前无管理器，组合即够）。"""
        agent = _mk_read_agent(tmp_path, monkeypatch)
        disposers = [
            agent.add_step_hook("pre", lambda _t: None, name="a"),
            agent.add_tool_hook("post", lambda n, a, r: None, name="b"),
        ]
        assert len(agent._step_hooks_pre) == 1 and len(agent._tool_hooks_post) == 1  # 仅 b（v2.26：audit 改走事件通道）
        for d in disposers:
            d()
        assert "a" not in agent._step_hooks_pre
        assert "b" not in agent._tool_hooks_post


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


class TestReflectAnomaly:
    """reflect_frequency=anomaly 档（v3.1）：milestone + 工具失败信号（debug 管不到的）。"""

    def _mk(self, tmp_path, monkeypatch, frequency="anomaly"):
        agent = _mk_agent(tmp_path, monkeypatch)
        agent.phase = "execute"
        agent.reflect_enabled = True
        agent.reflect_frequency = frequency
        return agent

    def _hook(self, agent, tool_calls, run_failure, statuses):
        from luna_agent.engine.agent import StepResult

        step = StepResult(text="", tool_calls=tool_calls, run_failure=run_failure,
                           tool_results=[], tool_statuses=statuses)
        agent._reflect_hook(step, 0)
        return [m for m in agent.messages
                if m["role"] == "system" and "执行自检" in str(m.get("content", ""))]

    def test_anomaly_triggers_on_tool_failure(self, tmp_path, monkeypatch):
        """非 run 工具失败（read 文件不存在等）→ anomaly 档触发反思。"""
        agent = self._mk(tmp_path, monkeypatch)
        checked = self._hook(
            agent,
            {0: {"id": "c0", "name": "read", "arguments": '{"path": "a.py"}'}},
            None,
            [("read", "failed", "文件不存在")],
        )
        assert checked, "工具失败未触发 anomaly 反思"

    def test_anomaly_run_failure_via_milestone(self, tmp_path, monkeypatch):
        """run 失败 → 仍触发（run ∈ milestone，成败都反思方向；debug 管重试、reflect 管方向，分工互补）。"""
        agent = self._mk(tmp_path, monkeypatch)
        checked = self._hook(
            agent,
            {0: {"id": "c0", "name": "run", "arguments": '{"command": "pytest"}'}},
            "[run-failed] 测试失败",
            [("run", "failed", "[run-failed] 测试失败")],
        )
        assert checked, "run 失败经 milestone 语义应触发反思（debug 管重试，reflect 管方向）"

    def test_anomaly_includes_milestone(self, tmp_path, monkeypatch):
        """anomaly 档保留 milestone 语义：状态变更工具仍触发。"""
        agent = self._mk(tmp_path, monkeypatch)
        checked = self._hook(
            agent,
            {0: {"id": "c0", "name": "memory_save", "arguments": '{"topic": "t"}'}},
            None,
            [("memory_save", "success", "已保存")],
        )
        assert checked

    def test_anomaly_skips_all_success(self, tmp_path, monkeypatch):
        """全部成功且非状态变更工具 → 不触发（成本克制）。"""
        agent = self._mk(tmp_path, monkeypatch)
        checked = self._hook(
            agent,
            {0: {"id": "c0", "name": "read", "arguments": '{"path": "a.py"}'}},
            None,
            [("read", "success", "内容")],
        )
        assert not checked

    def test_summary_includes_result_snippet(self, tmp_path, monkeypatch):
        """结果概要随摘要注入（触发反思时模型能看到失败/异常信号——B/E 并入方案）。"""
        agent = self._mk(tmp_path, monkeypatch)
        checked = self._hook(
            agent,
            {0: {"id": "c0", "name": "edit", "arguments": '{"path": "a.py"}'}},
            None,
            [("edit", "success", "已修改")],
        )
        assert checked
        assert any("已修改" in str(m.get("content", "")) for m in agent.messages)

    def test_milestone_behavior_unchanged(self, tmp_path, monkeypatch):
        """回归：milestone 档不因新增字段改变行为。"""
        agent = self._mk(tmp_path, monkeypatch, frequency="milestone")
        # read 失败但非状态变更工具 → milestone 不触发
        checked = self._hook(
            agent,
            {0: {"id": "c0", "name": "read", "arguments": '{"path": "a.py"}'}},
            None,
            [("read", "failed", "文件不存在")],
        )
        assert not checked
        # 状态变更工具 → milestone 触发
        checked2 = self._hook(
            agent,
            {0: {"id": "c1", "name": "edit", "arguments": '{"path": "a.py"}'}},
            None,
            [("edit", "success", "已修改")],
        )
        assert checked2

    def test_anomaly_ignores_interrupted(self, tmp_path, monkeypatch):
        """用户主动中断（interrupted）有意不触发 anomaly——打断不是需要反思的异常。"""
        agent = self._mk(tmp_path, monkeypatch)
        checked = self._hook(
            agent,
            {0: {"id": "c0", "name": "read", "arguments": '{"path": "a.py"}'}},
            None,
            [("read", "interrupted", "")],
        )
        assert not checked, "interrupted 不应触发反思"

    def test_anomaly_mixed_step_keeps_each_snippet(self, tmp_path, monkeypatch):
        """混合 step（同名一成功一失败）：触发 + 摘要逐行保留各自 snippet（不覆盖）。"""
        agent = self._mk(tmp_path, monkeypatch)
        checked = self._hook(
            agent,
            {
                0: {"id": "c0", "name": "read", "arguments": '{"path": "a.py"}'},
                1: {"id": "c1", "name": "read", "arguments": '{"path": "b.py"}'},
            },
            None,
            [("read", "success", "正常内容"), ("read", "failed", "文件不存在")],
        )
        assert checked, "混合 step 含失败应触发"
        content = next(m["content"] for m in agent.messages
                       if m["role"] == "system" and "执行自检" in str(m.get("content", "")))
        assert "正常内容" in content and "文件不存在" in content, "同名工具 snippet 被覆盖"

    def test_summary_includes_extended_params(self, tmp_path, monkeypatch):
        """P1-4 白名单扩参：教学工具高频参数（expression/topic/answer）进入自检摘要。"""
        agent = self._mk(tmp_path, monkeypatch)
        checked = self._hook(
            agent,
            {0: {"id": "c0", "name": "math_calc", "arguments": '{"expression": "x**2 + 1"}'}},
            None,
            [("math_calc", "success", "计算结果")],
        )
        assert not checked  # math_calc 非 milestone 且 success → anomaly 档不触发；用 always 档验证摘要含参数
        agent2 = self._mk(tmp_path, monkeypatch, frequency="always")
        checked2 = self._hook(
            agent2,
            {0: {"id": "c0", "name": "math_calc", "arguments": '{"expression": "x**2 + 1"}'}},
            None,
            [("math_calc", "success", "计算结果")],
        )
        assert checked2
        content = next(m["content"] for m in agent2.messages
                       if m["role"] == "system" and "执行自检" in str(m.get("content", "")))
        assert "expression" in content and "x**2 + 1" in content, "扩参后 expression 未入摘要"

    def test_long_param_truncated(self, tmp_path, monkeypatch):
        """长参数（code/expression）截断，防摘要膨胀。"""
        agent = self._mk(tmp_path, monkeypatch, frequency="always")
        long_code = "print(" + "'x'" * 300 + ")"  # 600+ 字符
        checked = self._hook(
            agent,
            {0: {"id": "c0", "name": "code_run", "arguments": '{"code": "%s"}' % long_code}},
            None,
            [("code_run", "success", "ok")],
        )
        assert checked
        content = next(m["content"] for m in agent.messages
                       if m["role"] == "system" and "执行自检" in str(m.get("content", "")))
        assert "…" in content, "长参数未截断"
        assert len(content) < 400, "摘要过长"


class TestOllamaReasoningCompat:
    """ollama/qwen3 OpenAI 兼容层思考字段（delta.reasoning）兼容（2026-09-01）。"""

    def test_ollama_reasoning_collected(self, tmp_path, monkeypatch):
        """delta.reasoning（ollama）应像 delta.reasoning_content（deepseek）一样被收集并透传。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        received: list[str] = []
        chunk = _chunk(_delta(content="回答", reasoning="本地模型的思考链", tool_calls=None))
        agent.llm = ScriptedLLM([[chunk]])
        _, text, _, reasoning = agent._stream_turn(lambda _: None, on_reason=received.append)
        assert text == "回答"
        assert reasoning == "本地模型的思考链"
        assert received == ["本地模型的思考链"]

    def test_ollama_reasoning_persisted_in_history(self, tmp_path, monkeypatch):
        """ollama 思考内容应落入 assistant 历史（reasoning_content 字段，供多轮回传/回显）。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        chunk = _chunk(_delta(content="回答", reasoning="思考链", tool_calls=None))
        agent.llm = ScriptedLLM([[chunk]])
        agent.chat("问题")
        msg = next(m for m in agent.messages if m["role"] == "assistant" and m.get("content"))
        assert msg.get("reasoning_content") == "思考链"
