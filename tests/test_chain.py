"""教学链路底座测试 — 链路表校验 / 运行时推进 / 主循环热插拔加载卸载与清零。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.teaching.agent as agent_mod  # noqa: E402
import luna_agent.engine.orchestration as chain_mod  # noqa: E402
from luna_agent.engine.orchestration import ChainError, ChainRuntime, parse_chain, parse_outcome  # noqa: E402
from luna_agent.teaching.tools import Tool  # noqa: E402


def _chain():
    return parse_chain({
        "id": "test-chain",
        "name": "测试链路",
        "entry": "s1",
        "subject": "pytest",
        "steps": [
            {"id": "s1", "step": "explain", "tools": ["read"], "prompt": "第一步：讲解", "next": "s2"},
            {"id": "s2", "step": "quiz", "tools": ["run"], "prompt": "第二步：出题", "next": "s3", "on_fail": "s3"},
            {"id": "s3", "step": "review", "prompt": "兜底：复习", "exit": True},
        ],
    })


def _chain_v2():
    """信号驱动链路：quiz 步必须 ask_user 工具完成，答错→补救，超时→收尾。"""
    return parse_chain({
        "id": "test-chain-v2",
        "name": "信号链路",
        "entry": "q",
        "steps": [
            {
                "id": "q", "step": "quiz", "tools": ["ask_user"],
                "complete_on": "tool:ask_user", "timeout_s": 90, "on_timeout": "rev",
                "on_outcome": {"correct": "rev", "wrong": "rem"},
                "prompt": "考察环节", "next": "rev",
            },
            {"id": "rem", "step": "review", "tools": ["read"], "prompt": "补救环节", "next": "rev"},
            {"id": "rev", "step": "review", "prompt": "收尾环节", "exit": True},
        ],
    })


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
    return TeachingAgent(
        project_root=str(tmp_path / "proj"),
        config_path=str(tmp_path / "nonexistent.yaml"),
        **kwargs,
    )


def _mk_chain_agent(tmp_path, monkeypatch, phase="execute"):
    agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
    read = Tool(name="read", description="读文件",
                parameters={"path": {"type": "string"}}, handler=lambda a: "内容", readonly=True)
    run = Tool(name="run", description="跑命令",
               parameters={"command": {"type": "string"}}, handler=lambda a: "已跑")
    agent.tool_map = {"read": read, "run": run}
    agent._all_tools = [read, run]
    agent.phase = phase
    return agent


class TestParseChain:
    def test_valid_chain_parses_ordered(self):
        c = _chain()
        assert c.id == "test-chain"
        assert c.entry == "s1"
        assert [s.id for s in c.ordered_steps()] == ["s1", "s2", "s3"]
        assert c.steps["s1"].tools == ["read"]
        assert c.steps["s3"].exit is True
        assert c.warnings == []

    def test_missing_entry_rejected(self):
        with pytest.raises(ChainError, match="entry"):
            parse_chain({"id": "c", "name": "n", "entry": "nope", "steps": [{"id": "s1", "step": "explain"}]})

    def test_duplicate_step_id_rejected(self):
        data = {"id": "c", "name": "n", "entry": "s1", "steps": [
            {"id": "s1", "step": "explain"}, {"id": "s1", "step": "quiz"},
        ]}
        with pytest.raises(ChainError, match="重复"):
            parse_chain(data)

    def test_dangling_next_rejected(self):
        data = {"id": "c", "name": "n", "entry": "s1", "steps": [
            {"id": "s1", "step": "explain", "next": "ghost"},
        ]}
        with pytest.raises(ChainError, match="引用不存在的 step"):
            parse_chain(data)

    def test_empty_steps_rejected(self):
        with pytest.raises(ChainError, match="steps"):
            parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": []})

    def test_unknown_step_type_accepted_no_warning(self):
        """引擎零教学观点：step 类型是自由字符串，词汇表归教学层（模板测试）校验。"""
        c = parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": [
            {"id": "s1", "step": "dance"},
        ]})
        assert c.warnings == []
        assert c.steps["s1"].step == "dance"

    def test_delay_s_valid_parses(self):
        c = parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": [
            {"id": "s1", "step": "explain", "delay_s": 2.5},
        ]})
        assert c.steps["s1"].delay_s == 2.5

    def test_delay_s_invalid_rejected(self):
        for bad in (0, -1, True, "3"):
            with pytest.raises(ChainError, match="delay_s"):
                parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": [
                    {"id": "s1", "step": "explain", "delay_s": bad},
                ]})

    def test_loop_valid_parses(self):
        c = parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": [
            {"id": "s1", "step": "quiz", "loop": 3},
        ]})
        assert c.steps["s1"].loop == 3

    def test_loop_default_one(self):
        c = parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": [
            {"id": "s1", "step": "quiz"},
        ]})
        assert c.steps["s1"].loop == 1

    def test_loop_invalid_rejected(self):
        for bad in (0, -2, True, 1.5, "3"):
            with pytest.raises(ChainError, match="loop"):
                parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": [
                    {"id": "s1", "step": "quiz", "loop": bad},
                ]})

    def test_tools_must_be_str_list(self):
        with pytest.raises(ChainError, match="tools"):
            parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": [
                {"id": "s1", "step": "explain", "tools": "read"},
            ]})


class TestChainRuntime:
    def test_activate_and_accessors(self):
        rt = ChainRuntime(_chain(), known_tools={"read", "run"})
        assert rt.active is False
        rt.activate()
        assert rt.active is True
        assert rt.current().id == "s1"
        assert rt.current_tools() == {"read"}
        assert rt.step_prompt() == "第一步：讲解"

    def test_advance_through_steps(self):
        rt = ChainRuntime(_chain())
        rt.activate()
        assert rt.advance() is True
        assert rt.current().id == "s2"
        assert rt.current_tools() == {"run"}
        assert rt.advance() is True  # s2 → s3
        assert rt.current().id == "s3"
        assert rt.current_tools() is None  # 未声明 → 不约束

    def test_advance_terminal_returns_false(self):
        rt = ChainRuntime(_chain())
        rt.activate()
        rt.advance()
        rt.advance()  # → s3（exit）
        assert rt.advance() is False  # 终步：链路结束

    def test_advance_no_next_returns_false(self):
        c = parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": [
            {"id": "s1", "step": "explain"},
        ]})
        rt = ChainRuntime(c)
        rt.activate()
        assert rt.advance() is False

    def test_failover_to_on_fail(self):
        rt = ChainRuntime(_chain())
        rt.activate()
        rt.advance()  # s1 → s2
        assert rt.failover() is True  # s2 → on_fail s3
        assert rt.current().id == "s3"

    def test_failover_without_on_fail_terminates(self):
        c = parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": [
            {"id": "s1", "step": "explain"},
        ]})
        rt = ChainRuntime(c)
        rt.activate()
        assert rt.failover() is False
        assert rt.active is False

    def test_deactivate_clears(self):
        rt = ChainRuntime(_chain())
        rt.activate()
        rt.deactivate()
        assert rt.active is False
        assert rt.current() is None
        assert rt.current_tools() is None
        assert rt.step_prompt() is None

    def test_unknown_tools_reported(self):
        c = parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": [
            {"id": "s1", "step": "explain", "tools": ["read", "ghost"]},
        ]})
        rt = ChainRuntime(c, known_tools={"read"})
        assert rt.unknown_tools == ["ghost"]


class TestAgentChainHotPlug:
    def test_set_chain_filters_tools(self, tmp_path, monkeypatch):
        agent = _mk_chain_agent(tmp_path, monkeypatch, phase="execute")
        agent.set_chain(_chain())
        assert [t.name for t in agent.tools] == ["read"]  # s1 只暴露 read

    def test_chain_cannot_escape_phase_readonly(self, tmp_path, monkeypatch):
        """plan 阶段只读规则优先于链路白名单——链路声明 run 也暴露不出来。"""
        agent = _mk_chain_agent(tmp_path, monkeypatch, phase="plan")
        agent.set_chain(_chain())
        assert [t.name for t in agent.tools] == ["read"]  # run 非只读，plan 下不可见

    def test_advance_changes_tool_visibility(self, tmp_path, monkeypatch):
        agent = _mk_chain_agent(tmp_path, monkeypatch, phase="execute")
        agent.set_chain(_chain())
        assert [t.name for t in agent.tools] == ["read"]
        agent._chain.advance()  # s1 → s2
        assert [t.name for t in agent.tools] == ["run"]

    def test_chain_step_hook_registered_and_removed(self, tmp_path, monkeypatch):
        agent = _mk_chain_agent(tmp_path, monkeypatch)
        agent.set_chain(_chain())
        assert "chain-step" in agent._step_hooks_pre
        agent.clear_chain()
        assert "chain-step" not in agent._step_hooks_pre
        assert agent.clear_chain() is None  # 幂等

    def test_execute_tool_rejects_outside_step_whitelist(self, tmp_path, monkeypatch):
        agent = _mk_chain_agent(tmp_path, monkeypatch, phase="execute")
        agent.set_chain(_chain())
        # 软链路（v2.20）：拒绝文案带「跳出环节/退出链路」出口引导（非硬拒）
        out = agent._execute_tool("run", {"command": "x"})  # s1 阶段 run 不可用
        assert "跳出环节" in out and "退出链路" in out
        assert "s1" in out and "read" in out
        assert "内容" in agent._execute_tool("read", {"path": "a.py"})

    def test_chat_advances_steps_and_returns_terminal_text(self, tmp_path, monkeypatch):
        agent = _mk_chain_agent(tmp_path, monkeypatch)
        agent.set_chain(_chain())
        llm = ScriptedLLM([
            [_text_chunk("第一步讲解内容")],
            [_text_chunk("第二步答题完成")],
            [_text_chunk("第三步复习收尾")],
        ])
        agent.llm = llm
        result = agent.chat("开始教学")
        assert result == "第三步复习收尾"
        # 每步 prompt 注入到对应请求
        assert any("第一步：讲解" in str(m.get("content", "")) for m in llm.sent[0])
        assert any("第二步：出题" in str(m.get("content", "")) for m in llm.sent[1])
        assert any("兜底：复习" in str(m.get("content", "")) for m in llm.sent[2])
        # 链路生命周期结束 → finally 清零
        assert agent.chain_status() is None
        assert "chain-step" not in agent._step_hooks_pre

    def test_chain_cleared_on_exception(self, tmp_path, monkeypatch):
        agent = _mk_chain_agent(tmp_path, monkeypatch)
        agent.set_chain(_chain())

        def boom(*_a, **_k):
            raise RuntimeError("链路执行中异常")

        agent._step = boom
        with pytest.raises(RuntimeError):
            agent.chat("开始")
        assert agent.chain_status() is None  # 异常路径也清零，无残留
        assert "chain-step" not in agent._step_hooks_pre

    def test_chain_cleared_on_turn_exhausted(self, tmp_path, monkeypatch):
        agent = _mk_chain_agent(tmp_path, monkeypatch, phase="execute")
        agent.set_chain(_chain())
        agent.max_turns = 3
        agent.reflect_enabled = False
        llm = ScriptedLLM([
            [_tool_call_chunk("read", '{"path": "a.py"}')],
            [_tool_call_chunk("read", '{"path": "b.py"}')],
            [_tool_call_chunk("read", '{"path": "c.py"}')],
            [_text_chunk("轮次将尽，收尾")],
        ])
        agent.llm = llm
        result = agent.chat("跑")
        assert "收尾" in result
        assert agent.chain_status() is None  # 收尾退出路径也清零

    def test_no_chain_no_interference(self, tmp_path, monkeypatch):
        agent = _mk_chain_agent(tmp_path, monkeypatch, phase="execute")
        assert agent.chain_status() is None
        assert agent._chain_advance_after_text() is False
        assert [t.name for t in agent.tools] == ["read", "run"]


# ═══════════════════════════════════════════════════════════════
# v2：信号驱动（complete_on / on_outcome / 超时）+ 忠实观测
# ═══════════════════════════════════════════════════════════════

class TestParseChainV2:
    def test_complete_on_valid_values(self):
        for co in ("text", "tool", "tool:ask_user"):
            c = parse_chain({"id": "c", "name": "n", "entry": "s", "steps": [
                {"id": "s", "step": "quiz", "complete_on": co},
            ]})
            assert c.steps["s"].complete_on == co

    def test_complete_on_invalid_rejected(self):
        with pytest.raises(ChainError, match="complete_on"):
            parse_chain({"id": "c", "name": "n", "entry": "s", "steps": [
                {"id": "s", "step": "quiz", "complete_on": "answer"},
            ]})

    def test_on_outcome_target_validated(self):
        with pytest.raises(ChainError, match="on_outcome"):
            parse_chain({"id": "c", "name": "n", "entry": "s", "steps": [
                {"id": "s", "step": "quiz", "on_outcome": {"wrong": "ghost"}},
            ]})

    def test_timeout_s_must_be_positive(self):
        for bad in (0, -1, "90", True):
            with pytest.raises(ChainError, match="timeout_s"):
                parse_chain({"id": "c", "name": "n", "entry": "s", "steps": [
                    {"id": "s", "step": "quiz", "timeout_s": bad},
                ]})

    def test_on_timeout_target_validated(self):
        with pytest.raises(ChainError, match="on_timeout"):
            parse_chain({"id": "c", "name": "n", "entry": "s", "steps": [
                {"id": "s", "step": "quiz", "on_timeout": "ghost"},
            ]})

    def test_full_v2_fields_preserved(self):
        c = _chain_v2()
        q = c.steps["q"]
        assert q.complete_on == "tool:ask_user"
        assert q.on_outcome == {"correct": "rev", "wrong": "rem"}
        assert q.timeout_s == 90
        assert q.on_timeout == "rev"


class TestChainRuntimeV2:
    def test_completion_text_default(self):
        rt = ChainRuntime(_chain())
        rt.activate()
        assert rt.completion(True, set()) is True
        assert rt.completion(False, {"read"}) is False

    def test_completion_tool_any(self):
        c = parse_chain({"id": "c", "name": "n", "entry": "s", "steps": [
            {"id": "s", "step": "run", "complete_on": "tool"},
        ]})
        rt = ChainRuntime(c)
        rt.activate()
        assert rt.completion(False, set()) is False
        assert rt.completion(False, {"run"}) is True

    def test_completion_tool_named(self):
        rt = ChainRuntime(_chain_v2())
        rt.activate()
        assert rt.completion(True, set()) is False  # 只说话不算完成
        assert rt.completion(False, {"read"}) is False  # 调错工具不算完成
        assert rt.completion(False, {"ask_user"}) is True

    def test_required_tool(self):
        rt = ChainRuntime(_chain_v2())
        rt.activate()
        assert rt.required_tool() == "ask_user"

    def test_transition_outcome_mapping(self):
        rt = ChainRuntime(_chain_v2())
        rt.activate()
        assert rt.transition(outcome="wrong") is True  # → rem
        assert rt.current().id == "rem"

    def test_transition_outcome_correct(self):
        rt = ChainRuntime(_chain_v2())
        rt.activate()
        assert rt.transition(outcome="correct") is True  # → rev（跳过补救）
        assert rt.current().id == "rev"

    def test_transition_unknown_outcome_falls_to_next(self):
        rt = ChainRuntime(_chain_v2())
        rt.activate()
        assert rt.transition(outcome="mystery") is True  # 未声明 → next
        assert rt.current().id == "rev"

    def test_transition_timeout_prefers_on_timeout(self):
        rt = ChainRuntime(_chain_v2())
        rt.activate()
        assert rt.transition(timeout=True) is True
        assert rt.current().id == "rev"  # on_timeout 命中

    def test_transition_timeout_falls_back_on_fail(self):
        c = parse_chain({"id": "c", "name": "n", "entry": "s", "steps": [
            {"id": "s", "step": "quiz", "on_fail": "f", "timeout_s": 10},
            {"id": "f", "step": "review", "exit": True},
        ]})
        rt = ChainRuntime(c)
        rt.activate()
        assert rt.transition(timeout=True) is True
        assert rt.current().id == "f"

    def test_transition_timeout_no_target_terminates(self):
        c = parse_chain({"id": "c", "name": "n", "entry": "s", "steps": [
            {"id": "s", "step": "quiz", "timeout_s": 10},
        ]})
        rt = ChainRuntime(c)
        rt.activate()
        assert rt.transition(timeout=True) is False  # 无兜底 → 终止

    def _loop_chain(self, loop=3, with_fail=True):
        steps = [
            {"id": "q", "step": "quiz", "loop": loop,
             "on_outcome": {"correct": "fb", "wrong": "q"}, "next": "fb"},
            {"id": "fb", "step": "review", "exit": True},
        ]
        if with_fail:
            steps[0]["on_fail"] = "fb"
        return parse_chain({"id": "c", "name": "n", "entry": "q", "steps": steps})

    def test_loop_self_retry_within_bound(self):
        """真循环（A2）：wrong 自环重练，loop 上限内允许；超限改走 on_fail。"""
        rt = ChainRuntime(self._loop_chain(loop=3))
        rt.activate()
        assert rt.transition(outcome="wrong") is True  # 第 2 次进入 q
        assert rt.current().id == "q"
        assert rt.transition(outcome="wrong") is True  # 第 3 次进入 q（=loop）
        assert rt.current().id == "q"
        assert rt.transition(outcome="wrong") is True  # 超限 → 改走 on_fail fb
        assert rt.current().id == "fb"

    def test_loop_exhausted_without_fallback_terminates(self):
        rt = ChainRuntime(self._loop_chain(loop=2, with_fail=False))
        rt.activate()
        assert rt.transition(outcome="wrong") is True  # 第 2 次进入 q
        assert rt.current().id == "q"
        assert rt.transition(outcome="wrong") is False  # 超限且无兜底 → 终止
        assert rt.step_log[-1]["reason"] == "loop-exhausted"

    def test_default_loop_blocks_reentry(self):
        """loop 缺省 1：任何重复进入都被守卫（引擎必然终止）。"""
        rt = ChainRuntime(self._loop_chain(loop=1))
        rt.activate()
        assert rt.transition(outcome="wrong") is True  # 自环目标已耗尽 → 改走 on_fail
        assert rt.current().id == "fb"

    def test_loop_correct_exits_normally(self):
        rt = ChainRuntime(self._loop_chain(loop=3))
        rt.activate()
        assert rt.transition(outcome="correct") is True
        assert rt.current().id == "fb"

    def test_timer_sets_flag_only(self):
        import time
        c = parse_chain({"id": "c", "name": "n", "entry": "s", "steps": [
            {"id": "s", "step": "quiz", "timeout_s": 0.05},
        ]})
        rt = ChainRuntime(c)
        rt.activate()
        assert rt.timeout_pending() is False
        time.sleep(0.15)
        assert rt.timeout_pending() is True
        assert rt.current().id == "s"  # 状态未变——flag 只由主循环线程消费
        assert rt.consume_timeout() == "s"
        assert rt.timeout_pending() is False

    def test_stale_step_timer_is_noop(self):
        import time
        c = parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": [
            {"id": "s1", "step": "explain", "timeout_s": 0.05, "next": "s2"},
            {"id": "s2", "step": "review", "exit": True},
        ]})
        rt = ChainRuntime(c)
        rt.activate()
        rt.transition()  # s1 → s2（s2 无预算）
        time.sleep(0.15)
        assert rt.timeout_pending() is False  # 过期 step 的计时器 no-op

    def test_cancel_timer_prevents_flag(self):
        import time
        c = parse_chain({"id": "c", "name": "n", "entry": "s", "steps": [
            {"id": "s", "step": "quiz", "timeout_s": 0.05},
        ]})
        rt = ChainRuntime(c)
        rt.activate()
        rt.cancel_timer()
        time.sleep(0.15)
        assert rt.timeout_pending() is False

    def test_delay_sets_flag_only(self):
        """delay_s（v2.16 A1）：完成信号满足后停顿——计时器只置 flag，状态不变。"""
        import time
        c = parse_chain({"id": "c", "name": "n", "entry": "s", "steps": [
            {"id": "s", "step": "explain", "timeout_s": 30, "delay_s": 0.05, "next": "s2"},
            {"id": "s2", "step": "quiz", "exit": True},
        ]})
        rt = ChainRuntime(c)
        rt.activate()
        rt.start_delay(0.05)
        assert rt.delay_pending() is False
        assert rt.status()["delay_until"] is not None  # 前端倒计时基准
        time.sleep(0.15)
        assert rt.delay_pending() is True
        assert rt.current().id == "s"  # 状态未变——flag 只由主循环线程消费
        assert rt.timeout_pending() is False  # start_delay 已清空本步 timeout 预算
        assert rt.consume_delay() == "s"
        assert rt.delay_pending() is False
        assert rt.status()["delay_until"] is None

    def test_stale_step_delay_timer_is_noop(self):
        import time
        c = parse_chain({"id": "c", "name": "n", "entry": "s1", "steps": [
            {"id": "s1", "step": "explain", "delay_s": 0.05, "next": "s2"},
            {"id": "s2", "step": "review", "exit": True},
        ]})
        rt = ChainRuntime(c)
        rt.activate()
        rt.start_delay(0.05)
        rt.transition()  # 迁移后旧 step 的 delay 计时器 no-op
        time.sleep(0.15)
        assert rt.delay_pending() is False

    def test_deactivate_cancels_delay(self):
        c = parse_chain({"id": "c", "name": "n", "entry": "s", "steps": [
            {"id": "s", "step": "explain", "delay_s": 10},
        ]})
        rt = ChainRuntime(c)
        rt.activate()
        rt.start_delay(10)
        assert rt.status()["delay_until"] is not None
        rt.deactivate()
        assert rt.delay_pending() is False
        assert rt.status()["delay_until"] is None  # cancel_delay 清基准

    def test_step_log_records_transitions(self):
        rt = ChainRuntime(_chain_v2())
        rt.activate()
        rt.transition(outcome="wrong")  # q → rem
        log = rt.step_log
        assert log[0]["id"] == "q"
        assert log[0]["reason"] == "outcome:wrong"
        assert log[0]["outcome"] == "wrong"
        assert log[0]["completed_at"] is not None
        assert isinstance(log[0]["duration_s"], float)
        assert log[1]["id"] == "rem"

    def test_parse_outcome_last_wins(self):
        assert parse_outcome(["前缀 [outcome:wrong] 后缀"]) == "wrong"
        assert parse_outcome(["[outcome:wrong]", "[outcome:correct]"]) == "correct"
        assert parse_outcome(["没有标记"]) is None
        assert parse_outcome([]) is None


class TestAskUserJudge:
    """ask_user 机械判定（2026-08-18 修复）：correct 数据槽 + 整串匹配。

    旧实现把整个 options 当正确集 + re.split 切碎答案 → outcome 与真实对错无关
    （答错的无逗号选项判 correct、答对的含逗号选项判 wrong——实机监控发现）。
    """

    _MISSING = object()

    OPTIONS = [
        "一个二维数组，每个位置存一个 0~255 的数字",
        "一个三维数组，形状是 (高, 宽, 3)，3 代表 B、G、R 三个通道",
        "一个二维数组，每个位置存一个颜色名称字符串",
        "一个四维数组",
    ]
    CORRECT = [OPTIONS[1]]

    def _ask(self, tmp_path, answer, correct=_MISSING, multi=False):
        from luna_agent.teaching import tools as tools_mod

        tools = tools_mod.make_tools(
            str(tmp_path), ask_callback=lambda q, o, m, s: {"answer": answer, "skipped": False}
        )
        ask = next(t for t in tools if t.name == "ask_user")
        args = {"question": "彩色图片在内存里是什么结构？", "options": self.OPTIONS, "multi": multi}
        if correct is not self._MISSING:
            args["correct"] = correct
        return ask.handler(args)

    def test_correct_option_with_commas_matches(self, tmp_path):
        """含中文逗号的正确选项整串匹配 → correct（旧实现切碎误判 wrong）。"""
        out = self._ask(tmp_path, self.OPTIONS[1], correct=self.CORRECT)
        assert "[outcome:correct]" in out

    def test_wrong_option_without_commas_rejected(self, tmp_path):
        """无逗号的错误选项不再被判 correct（旧实现：正确集=全部 options）。"""
        out = self._ask(tmp_path, self.OPTIONS[3], correct=self.CORRECT)
        assert "[outcome:wrong]" in out

    def test_wrong_in_set_option_rejected(self, tmp_path):
        out = self._ask(tmp_path, self.OPTIONS[0], correct=self.CORRECT)
        assert "[outcome:wrong]" in out

    def test_missing_correct_no_outcome(self, tmp_path):
        """未声明 correct → 不判定、无 outcome 标记（信号缺失不撒谎，链路不据此分流）。"""
        out = self._ask(tmp_path, self.OPTIONS[1])
        assert "[outcome:" not in out
        assert "未判定对错" in out

    def test_multi_answer_parts_match(self, tmp_path):
        out = self._ask(
            tmp_path, f"{self.OPTIONS[1]}\n{self.OPTIONS[0]}",
            correct=[self.OPTIONS[1], self.OPTIONS[0]], multi=True,
        )
        assert "[outcome:correct]" in out

    def test_multi_answer_missing_one_wrong(self, tmp_path):
        out = self._ask(
            tmp_path, self.OPTIONS[1],
            correct=[self.OPTIONS[1], self.OPTIONS[0]], multi=True,
        )
        assert "[outcome:wrong]" in out

    def test_invalid_correct_type(self, tmp_path):
        out = self._ask(tmp_path, "x", correct="不是数组")
        assert "参数错误" in out


class TestAgentChainV2:
    def _mk_ask_agent(self, tmp_path, monkeypatch, ask_result="[ask-result]\n学生选择: A\n[outcome:wrong]"):
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        read = Tool(name="read", description="读文件",
                    parameters={"path": {"type": "string"}}, handler=lambda a: "内容", readonly=True)
        ask = Tool(name="ask_user", description="提问",
                   parameters={"question": {"type": "string"}, "options": {"type": "array"}},
                   handler=lambda a: ask_result, readonly=True)
        agent.tool_map = {"read": read, "ask_user": ask}
        agent._all_tools = [read, ask]
        agent.phase = "execute"
        return agent

    def test_quiz_step_requires_ask_user(self, tmp_path, monkeypatch):
        """complete_on=tool:ask_user：模型只说话 → 引擎拦截纠正；调工具后才推进。"""
        agent = self._mk_ask_agent(tmp_path, monkeypatch)
        agent.set_chain(_chain_v2())
        llm = ScriptedLLM([
            [_text_chunk("这道题选A")],                          # 违规：只说话不出题
            [_tool_call_chunk("ask_user", '{"question":"q","options":["A"]}')],
            [_text_chunk("补救讲解")],                           # rem 步（outcome wrong）
            [_text_chunk("收尾文本")],                           # rev 终步
        ])
        agent.llm = llm
        result = agent.chat("开始")
        assert result == "收尾文本"
        # 第一次违规后注入了纠正
        assert any("要求先调用工具「ask_user」" in str(m.get("content", "")) for m in llm.sent[1])
        # outcome wrong → 补救环节 prompt 注入
        assert any("补救环节" in str(m.get("content", "")) for m in llm.sent[2])

    def test_on_outcome_correct_skips_remediation(self, tmp_path, monkeypatch):
        agent = self._mk_ask_agent(tmp_path, monkeypatch, ask_result="[outcome:correct]")
        agent.set_chain(_chain_v2())
        llm = ScriptedLLM([
            [_tool_call_chunk("ask_user", '{"question":"q","options":["A"]}')],
            [_text_chunk("收尾文本")],
        ])
        agent.llm = llm
        assert agent.chat("开始") == "收尾文本"
        # correct → rev（跳过 rem）：第二次请求注入的是收尾 prompt 而非补救 prompt
        assert any("收尾环节" in str(m.get("content", "")) for m in llm.sent[1])
        assert not any("补救环节" in str(m.get("content", "")) for m in llm.sent[1])

    def _mk_cap_chain(self):
        """纠错上限链路：quiz 步 on_fail 兜底（无 on_outcome）。"""
        return parse_chain({
            "id": "test-chain-cap",
            "name": "纠错上限链路",
            "entry": "q",
            "steps": [
                {
                    "id": "q", "step": "quiz", "tools": ["ask_user"],
                    "complete_on": "tool:ask_user", "timeout_s": 90,
                    "on_fail": "fb", "prompt": "考察环节", "next": "fb",
                },
                {"id": "fb", "step": "review", "prompt": "兜底环节", "exit": True},
            ],
        })

    def test_correction_cap_fails_over(self, tmp_path, monkeypatch):
        """tool:{name} 步连续 3 轮纯文本 → on_fail 兜底迁移，不再烧满 step 超时
        （2026-08-18 监控修复：实测模型连发 10+ 轮重复文本直至 90s 超时才被救场）。"""
        agent = self._mk_ask_agent(tmp_path, monkeypatch)
        agent.set_chain(self._mk_cap_chain())
        llm = ScriptedLLM([
            [_text_chunk("只说话一")],
            [_text_chunk("只说话二")],
            [_text_chunk("只说话三")],
            [_text_chunk("兜底文本")],
        ])
        agent.llm = llm
        result = agent.chat("开始")
        assert result == "兜底文本"
        # 前 3 轮注入纠正，第 4 次请求（failover 后）注入兜底说明
        assert any("要求先调用工具「ask_user」" in str(m.get("content", "")) for m in llm.sent[1])
        assert any("要求先调用工具「ask_user」" in str(m.get("content", "")) for m in llm.sent[2])
        assert any("要求先调用工具「ask_user」" in str(m.get("content", "")) for m in llm.sent[3])
        assert any("已按流程表兜底规则" in str(m.get("content", "")) for m in llm.sent[3])
        # audit 记录 failover 兜底
        items = agent._audit.query(event_type="chain_step", days=1)
        assert any("failover" in str(it.get("detail")) for it in items)

    def test_repeat_detection_in_correction(self, tmp_path, monkeypatch):
        """同内容重复输出在纠正里点破（帮助模型跳出卡死循环）。"""
        agent = self._mk_ask_agent(tmp_path, monkeypatch)
        agent.set_chain(self._mk_cap_chain())
        llm = ScriptedLLM([
            [_text_chunk("重复文本")],
            [_text_chunk("重复文本")],
            [_tool_call_chunk("ask_user", '{"question":"q","options":["A"]}')],
            [_text_chunk("兜底文本")],
        ])
        agent.llm = llm
        assert agent.chat("开始") == "兜底文本"
        assert any("与上一轮完全相同" in str(m.get("content", "")) for m in llm.sent[2])

    def test_timeout_flag_routes_to_on_timeout(self, tmp_path, monkeypatch):
        agent = self._mk_ask_agent(tmp_path, monkeypatch)
        agent.set_chain(_chain_v2())
        agent._chain._timeout_flag = "q"  # 模拟计时器置位
        llm = ScriptedLLM([
            [_text_chunk("收尾文本")],
        ])
        agent.llm = llm
        assert agent.chat("开始") == "收尾文本"
        assert any("环节「q」时间到" in str(m.get("content", "")) for m in llm.sent[0])
        assert any("收尾环节" in str(m.get("content", "")) for m in llm.sent[0])  # on_timeout → rev

    def test_free_mode_never_creates_timer(self, tmp_path, monkeypatch):
        """无链路 = 引擎零存在：Timer 从未被创建。"""
        created = []
        real_timer = chain_mod._ThreadTimer

        def fake_timer(*args, **kwargs):
            created.append(args)
            return real_timer(*args, **kwargs)

        monkeypatch.setattr(chain_mod, "_ThreadTimer", fake_timer)
        agent = _mk_chain_agent(tmp_path, monkeypatch, phase="execute")
        llm = ScriptedLLM([[_text_chunk("自由模式回答")]])
        agent.llm = llm
        assert agent.chat("随便聊") == "自由模式回答"
        assert created == []
        assert "chain-step" not in agent._step_hooks_pre

    def test_on_chain_callback_receives_transitions(self, tmp_path, monkeypatch):
        """on_chain 回调（v2.16 状态可感知）：步骤迁移实时推送状态，聊天结束推 None。"""
        agent = self._mk_ask_agent(tmp_path, monkeypatch, ask_result="[outcome:correct]")
        agent.set_chain(_chain_v2())
        llm = ScriptedLLM([
            [_tool_call_chunk("ask_user", '{"question":"q","options":["A"]}')],
            [_text_chunk("收尾文本")],
        ])
        agent.llm = llm
        seen = []
        result = agent.chat("开始", on_chain=lambda s: seen.append(s))
        assert result == "收尾文本"
        assert seen, "步骤迁移应触发 on_chain"
        assert seen[-1] is None  # 收尾清零 → None（前端收起徽章）
        currents = [s["current"] for s in seen if s is not None]
        assert "rev" in currents  # 迁移事件带新当前步

    def test_on_chain_free_mode_silent(self, tmp_path, monkeypatch):
        """自由模式零影响不变式：无链路时 on_chain 零调用。"""
        agent = self._mk_ask_agent(tmp_path, monkeypatch)
        llm = ScriptedLLM([[_text_chunk("自由回答")]])
        agent.llm = llm
        seen = []
        assert agent.chat("闲聊", on_chain=lambda s: seen.append(s)) == "自由回答"
        assert seen == []

    def _mk_delay_chain(self, delay):
        return parse_chain({
            "id": "test-chain-delay", "name": "停顿链路", "entry": "q",
            "steps": [
                {"id": "q", "step": "quiz", "tools": ["ask_user"], "complete_on": "tool:ask_user",
                 "delay_s": delay, "prompt": "考察环节", "next": "rev"},
                {"id": "rev", "step": "review", "prompt": "收尾环节", "exit": True},
            ],
        })

    def test_delay_s_waits_then_transitions(self, tmp_path, monkeypatch):
        """delay_s（A1）：完成信号满足后主循环阻塞等 flag，到期自动迁移下一轮——同 chat 内自动出题。"""
        import luna_agent.engine.agent as engine_agent_mod

        monkeypatch.setattr(engine_agent_mod, "_CHAIN_DELAY_POLL_S", 0.01)
        agent = self._mk_ask_agent(tmp_path, monkeypatch, ask_result="[outcome:correct]")
        agent.set_chain(self._mk_delay_chain(0.1))
        llm = ScriptedLLM([
            [_tool_call_chunk("ask_user", '{"question":"q","options":["A"]}')],
            [_text_chunk("收尾文本")],
        ])
        agent.llm = llm
        seen = []
        result = agent.chat("开始", on_chain=lambda s: seen.append(s))
        assert result == "收尾文本"
        # 停顿开始事件带 delay_until（前端倒计时基准）；到期自动迁移，无需用户再发消息
        assert any(s is not None and s.get("delay_until") is not None for s in seen)
        currents = [s["current"] for s in seen if s is not None]
        assert "rev" in currents

    def test_delay_cancelled_by_stop(self, tmp_path, monkeypatch):
        """delay 等待期间 cancel_event 置位 → 立即退出，finally 清零（不干等 30s）。"""
        import threading
        import time

        import luna_agent.engine.agent as engine_agent_mod

        monkeypatch.setattr(engine_agent_mod, "_CHAIN_DELAY_POLL_S", 0.01)
        agent = self._mk_ask_agent(tmp_path, monkeypatch, ask_result="[outcome:correct]")
        agent.set_chain(self._mk_delay_chain(30))
        llm = ScriptedLLM([
            [_tool_call_chunk("ask_user", '{"question":"q","options":["A"]}')],
        ])
        agent.llm = llm
        cancel = threading.Event()
        threading.Thread(target=lambda: (time.sleep(0.3), cancel.set()), daemon=True).start()
        started = time.time()
        result = agent.chat("开始", cancel_event=cancel)
        assert result == ""
        assert time.time() - started < 5  # 未等满 30s 停顿
        assert agent.chain_status() is None  # finally 清零（含 delay 计时器）

    def test_loop_retries_then_advances(self, tmp_path, monkeypatch):
        """真循环端到端（A2）：答错自环重练 → 再答对 → 前进；逐次结果驱动，loop 上限兜底。"""
        results = iter(["[ask-result]\n错\n[outcome:wrong]", "[ask-result]\n对\n[outcome:correct]"])
        agent = self._mk_ask_agent(tmp_path, monkeypatch)
        agent.tool_map["ask_user"].handler = lambda a: next(results)
        agent.set_chain(parse_chain({
            "id": "test-chain-loop", "name": "循环链路", "entry": "q",
            "steps": [
                {"id": "q", "step": "quiz", "tools": ["ask_user"], "complete_on": "tool:ask_user",
                 "loop": 2, "on_fail": "fb",
                 "on_outcome": {"correct": "fb", "wrong": "q"}, "prompt": "考察环节", "next": "fb"},
                {"id": "fb", "step": "review", "prompt": "收尾环节", "exit": True},
            ],
        }))
        llm = ScriptedLLM([
            [_tool_call_chunk("ask_user", '{"question":"q","options":["A"]}')],
            [_tool_call_chunk("ask_user", '{"question":"q","options":["A"]}')],
            [_text_chunk("收尾文本")],
        ])
        agent.llm = llm
        assert agent.chat("开始") == "收尾文本"
        import json as _json
        runs_file = tmp_path / "agent_root" / "memory" / "learner" / "default" / "chain-runs.json"
        steps = _json.loads(runs_file.read_text(encoding="utf-8"))["runs"][-1]["steps"]
        assert [s["id"] for s in steps] == ["q", "q", "fb"]  # 自环一次 → 前进
        assert steps[0]["reason"] == "outcome:wrong"
        assert steps[1]["reason"] == "outcome:correct"

    def test_writeback_learner_store_and_audit(self, tmp_path, monkeypatch):
        agent = self._mk_ask_agent(tmp_path, monkeypatch, ask_result="[outcome:correct]")
        agent.set_chain(_chain_v2())
        llm = ScriptedLLM([
            [_tool_call_chunk("ask_user", '{"question":"q","options":["A"]}')],
            [_text_chunk("收尾文本")],
        ])
        agent.llm = llm
        agent.chat("开始")
        # learner_store 回写：chain-runs.json 有本次运行（q→rev 两步）
        runs_file = tmp_path / "agent_root" / "memory" / "learner" / "default" / "chain-runs.json"
        import json as _json
        data = _json.loads(runs_file.read_text(encoding="utf-8"))
        assert len(data["runs"]) == 1
        run = data["runs"][0]
        assert run["chain_id"] == "test-chain-v2"
        assert [s["id"] for s in run["steps"]] == ["q", "rev"]
        # audit 落库：chain_start / chain_step / chain_end
        types = {r["event_type"] for r in agent._audit.query(event_type="", days=1)}
        assert {"chain_start", "chain_step", "chain_end"} <= types

    def test_reset_clears_residual_chain(self, tmp_path, monkeypatch):
        """重置对话即卸载残留链路（2026-08-18 安全评审修复：此前链路挂到下次 chat 才清零）。"""
        agent = self._mk_ask_agent(tmp_path, monkeypatch)
        agent.set_chain(_chain_v2())
        assert agent.chain_status() is not None
        agent.reset()
        assert agent.chain_status() is None
        assert "chain-step" not in agent._step_hooks_pre

    def test_set_style_clears_residual_chain(self, tmp_path, monkeypatch):
        """切换导师即卸载残留链路。"""
        agent = self._mk_ask_agent(tmp_path, monkeypatch)
        agent.set_chain(_chain_v2())
        assert agent.chain_status() is not None
        monkeypatch.setattr(agent, "valid_styles", ["luna", "artemis"])
        agent.set_style("artemis")
        assert agent.chain_status() is None
        assert "chain-step" not in agent._step_hooks_pre


class TestSoftChain:
    """方向 A 软链路（v2.20）：上下文永续 / 跳出口令 / 白名单软提示。"""

    def test_exit_command_clears_chain_keeps_history(self, tmp_path, monkeypatch):
        """「退出链路」口令：链路卸载、对话消息保留（无 reset），注入退出说明。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        read = Tool(name="read", description="读文件", parameters={"path": {"type": "string"}},
                    handler=lambda a: "内容", readonly=True)
        agent.tool_map = {"read": read}
        agent._all_tools = [read]
        agent.phase = "execute"
        agent.set_chain(_chain_v2())
        assert agent._chain is not None and agent._chain.active
        agent.messages = [
            {"role": "user", "content": "前面聊过项目上下文"},
            {"role": "assistant", "content": "好的，继续"},
        ]
        llm = ScriptedLLM([[_text_chunk("好的，已退出链路，随时继续")]])
        agent.llm = llm
        result = agent.chat("退出链路")
        assert "已退出链路" in result
        roles = [m["role"] for m in agent.messages]
        assert "user" in roles and "assistant" in roles  # 对话保留（无 reset）
        assert any("用户已退出链路" in str(m.get("content", "")) for m in agent.messages if m["role"] == "system")
        # 链路生命周期绑定单次 chat：chat 结束正常清理（注入仍在历史中）
        assert agent._chain is None

    def test_skip_command_advances(self, tmp_path, monkeypatch):
        """「跳出环节」口令：注入跳过说明并迁移到下一步（q → next=rev）。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        read = Tool(name="read", description="读文件", parameters={"path": {"type": "string"}},
                    handler=lambda a: "内容", readonly=True)
        agent.tool_map = {"read": read}
        agent._all_tools = [read]
        agent.phase = "execute"
        agent.set_chain(_chain_v2())
        # 断言迁移真实发生：包装 transition 记录调用（v2.21 评审补全——原用例未断言迁移目标；
        # 链路自动推进也会调 transition(outcome=…)，故以注入文本为准：仅在口令迁移成功时产生）
        calls: list[str] = []
        orig = agent._chain.transition

        def _wrapped(*args, **kwargs):
            calls.append("transition")
            return orig(*args, **kwargs)

        monkeypatch.setattr(agent._chain, "transition", _wrapped)
        llm = ScriptedLLM([[_text_chunk("已按你的要求跳到下一步")]])
        agent.llm = llm
        agent.chat("跳出环节")
        # 跳过注入在历史中；transition 确实被调用且迁移成功；链路正常收尾（单次 chat 生命周期）
        assert calls, "口令未触发 transition"
        assert any("用户请求跳过当前环节，已按流程表进入下一环节" in str(m.get("content", ""))
                   for m in agent.messages if m["role"] == "system")
        assert agent._chain is None

    def test_exit_command_with_punct_still_works(self, tmp_path, monkeypatch):
        """完整词匹配（v2.21）：带标点/空格的精确口令「退出链路。」仍触发，不误伤。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        read = Tool(name="read", description="读文件", parameters={"path": {"type": "string"}},
                    handler=lambda a: "内容", readonly=True)
        agent.tool_map = {"read": read}
        agent._all_tools = [read]
        agent.phase = "execute"
        agent.set_chain(_chain_v2())
        llm = ScriptedLLM([[_text_chunk("好的，已退出链路，随时继续")]])
        agent.llm = llm
        result = agent.chat(" 退出链路。")
        assert "已退出链路" in result
        assert any("用户已退出链路" in str(m.get("content", "")) for m in agent.messages if m["role"] == "system")

    def test_phrase_in_question_not_triggered(self, tmp_path, monkeypatch):
        """完整词匹配（v2.21）负面用例：普通问题含口令字样（引用/提问）不触发链路操作。

        先迁移到 rev（exit 终点步）再提问：链路 step 流程只调 1 次 LLM 即收尾；
        若口令被子串误触，会在链路操作分支注入「用户已退出链路」或「用户请求跳过…」说明。
        """
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        read = Tool(name="read", description="读文件", parameters={"path": {"type": "string"}},
                    handler=lambda a: "内容", readonly=True)
        agent.tool_map = {"read": read}
        agent._all_tools = [read]
        agent.phase = "execute"
        agent.set_chain(_chain_v2())
        agent._chain.transition()  # q → rev（终点）
        llm = ScriptedLLM([[_text_chunk("「退出链路」是指结束当前教学流程，回到自由对话。")]])
        agent.llm = llm
        result = agent.chat("「退出链路」是什么意思？")
        assert "结束当前教学流程" in result
        # 子串匹配会误触（注入退出/跳过说明）——完整词匹配不应产生任何口令注入
        assert not any("用户已退出链路" in str(m.get("content", "")) for m in agent.messages if m["role"] == "system")
        assert not any("用户请求跳过当前环节" in str(m.get("content", "")) for m in agent.messages if m["role"] == "system")

    def test_chain_command_full_word_match(self):
        """完整词匹配（v2.21）纯函数边界：精确口令（含标点/引号装饰）触发，问句/扩展句不触发。"""
        from luna_agent.engine.agent import _is_chain_command

        for t in ("退出链路", "退出链路。", " 「退出链路」", "退出链路！"):
            assert _is_chain_command(t, "退出链路"), t
        for t in ("「退出链路」是什么意思？", "如何退出链路？", "请退出链路",
                  "退出链路还是继续？", "退出链路中", "退出", ""):
            assert not _is_chain_command(t, "退出链路"), t
        assert _is_chain_command("跳出环节", "跳出环节")
        assert not _is_chain_command("退出链路", "跳出环节")

    def test_skip_on_last_step_ends_chain(self, tmp_path, monkeypatch):
        """流程已到终点时「跳出环节」→ 链路结束（回自由模式）。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        read = Tool(name="read", description="读文件", parameters={"path": {"type": "string"}},
                    handler=lambda a: "内容", readonly=True)
        agent.tool_map = {"read": read}
        agent._all_tools = [read]
        agent.phase = "execute"
        agent.set_chain(_chain_v2())
        agent._chain.transition()  # q → rev（终点）
        llm = ScriptedLLM([[_text_chunk("流程结束")]])
        agent.llm = llm
        agent.chat("跳出环节")
        assert any("流程已到终点" in str(m.get("content", "")) for m in agent.messages if m["role"] == "system")

    def test_purge_system_messages(self, tmp_path, monkeypatch):
        """purge_system_messages（v2.21）：删链路提示/纠正，保留对话与压缩摘要/执行自检。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        agent.messages = [
            {"role": "system", "content": "链路环节提示"},
            {"role": "user", "content": "问题"},
            {"role": "assistant", "content": "回答"},
            {"role": "system", "content": "[上下文摘要 — 早期对话已压缩]\n\n早期要点"},
            {"role": "system", "content": "[执行自检 — 内部判断，不要对用户输出这段话]\n自查结果"},
        ]
        agent.purge_system_messages()
        roles = [m["role"] for m in agent.messages]
        assert roles == ["user", "assistant", "system", "system"]  # 链路提示被删，摘要/自检保留
        contents = [str(m.get("content", "")) for m in agent.messages]
        assert any(c.startswith("[上下文摘要") for c in contents)
        assert any(c.startswith("[执行自检") for c in contents)

    def test_soft_whitelist_hint(self, tmp_path, monkeypatch):
        """环节白名单外工具 → 引导文案（含「跳出环节」「退出链路」出口，非硬拒）。"""
        agent = _mk_agent(tmp_path, monkeypatch, fresh=True)
        read = Tool(name="read", description="读文件", parameters={"path": {"type": "string"}},
                    handler=lambda a: "内容", readonly=True)
        ask = Tool(name="ask_user", description="提问",
                   parameters={"question": {"type": "string"}, "options": {"type": "array"}},
                   handler=lambda a: "[ask-result]\n学生选择: A\n[outcome:correct]", readonly=True)
        agent.tool_map = {"read": read, "ask_user": ask}
        agent._all_tools = [read, ask]
        agent.phase = "execute"
        agent.set_chain(_chain_v2())  # q 环节 tools=[ask_user]
        out = agent._execute_tool("read", {"path": "x"})
        assert "跳出环节" in out and "退出链路" in out
