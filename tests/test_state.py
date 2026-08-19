"""任务状态机测试 — engine/state.py。"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luna_agent.engine.state import AgentState, TaskStateMachine  # noqa: E402


class TestStateMachine:
    def test_initial_idle(self):
        m = TaskStateMachine()
        assert m.value == "idle"

    def test_legal_transitions(self):
        m = TaskStateMachine(AgentState.IDLE)
        m.transit(AgentState.PLANNING, reason="收到用户任务")
        assert m.value == "planning"
        m.transit(AgentState.EXECUTING, reason="开始动手")
        assert m.value == "executing"
        m.transit(AgentState.PENDING_CONFIRM, reason="命令审批")
        assert m.value == "pending_confirm"
        m.transit(AgentState.EXECUTING, reason="用户批准")
        assert m.value == "executing"
        m.transit(AgentState.IDLE, reason="本轮结束")
        assert m.value == "idle"

    def test_illegal_transition_raises(self):
        m = TaskStateMachine(AgentState.IDLE)
        with pytest.raises(ValueError, match="非法状态迁移"):
            m.transit(AgentState.PENDING_CONFIRM)

    def test_same_state_noop(self):
        m = TaskStateMachine(AgentState.PLANNING)
        assert m.transit(AgentState.PLANNING) == AgentState.PLANNING
        assert len(m.history) == 0  # 相同状态不记录

    def test_can_transit(self):
        m = TaskStateMachine(AgentState.PLANNING)
        assert m.can_transit(AgentState.EXECUTING)
        assert m.can_transit(AgentState.ROLLBACK)
        assert not m.can_transit(AgentState.PENDING_CONFIRM)  # PLANNING 不能直接去待确认

    def test_reset(self):
        m = TaskStateMachine(AgentState.EXECUTING)
        m.reset()
        assert m.value == "idle"
        assert m.history[-1][2] == "reset"

    def test_history_records_flow(self):
        m = TaskStateMachine(AgentState.IDLE)
        m.transit(AgentState.PLANNING, reason="任务")
        m.transit(AgentState.EXECUTING, reason="动手")
        assert [(f.value, t.value) for f, t, _ in m.history] == [("idle", "planning"), ("planning", "executing")]
