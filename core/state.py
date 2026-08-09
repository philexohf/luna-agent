"""显式任务状态机 — 工业 Agent 多步骤任务状态管理。

状态流转（面试要点：Agent 是多步任务，不是无状态一问一答）:

    IDLE ──收到用户任务──▶ PLANNING
    PLANNING ──信息足够、开始动手──▶ EXECUTING
    EXECUTING ──需要确认（run/edit 前）──▶ PENDING_CONFIRM
    PENDING_CONFIRM ──用户批准──▶ EXECUTING
    EXECUTING/PLANNING ──需要回滚──▶ ROLLBACK
    ROLLBACK ──回滚完成──▶ IDLE
    PLANNING ⇄ EXECUTING ──阶段切换（双向）──▶
    PLANNING/EXECUTING/ROLLBACK ──本轮结束──▶ IDLE

非法迁移抛 ValueError（状态机防御式设计：非法状态迁移即异常，
帮助学习者在调试时第一时间发现状态逻辑错误）。
"""

from __future__ import annotations

from enum import Enum


class AgentState(str, Enum):
    IDLE = "idle"                # 空闲，等待任务
    PLANNING = "planning"        # 规划：读代码/检索，产出方案（对应 plan 阶段）
    PENDING_CONFIRM = "pending_confirm"  # 待确认：高影响操作前等用户批准
    EXECUTING = "executing"      # 执行：运行测试/修改代码（对应 execute 阶段）
    ROLLBACK = "rollback"        # 回滚：快照回滚中


# 允许的迁移表: 当前状态 → 可到达的状态集合
_TRANSITIONS: dict[AgentState, frozenset[AgentState]] = {
    AgentState.IDLE: frozenset({AgentState.PLANNING, AgentState.EXECUTING}),
    AgentState.PLANNING: frozenset({AgentState.EXECUTING, AgentState.ROLLBACK, AgentState.IDLE}),
    AgentState.PENDING_CONFIRM: frozenset({AgentState.EXECUTING, AgentState.ROLLBACK, AgentState.PLANNING, AgentState.IDLE}),
    AgentState.EXECUTING: frozenset({AgentState.PENDING_CONFIRM, AgentState.ROLLBACK, AgentState.IDLE, AgentState.PLANNING}),
    AgentState.ROLLBACK: frozenset({AgentState.IDLE, AgentState.PLANNING, AgentState.EXECUTING}),
}


class TaskStateMachine:
    """轻量状态机：只维护合法迁移，记录流转历史供可观测面板展示。"""

    def __init__(self, initial: AgentState = AgentState.IDLE):
        self._state = initial
        self.history: list[tuple[AgentState, AgentState, str]] = []  # (from, to, reason)

    @property
    def state(self) -> AgentState:
        return self._state

    @property
    def value(self) -> str:
        return self._state.value

    def can_transit(self, target: AgentState) -> bool:
        return target in _TRANSITIONS.get(self._state, frozenset())

    def transit(self, target: AgentState, reason: str = "") -> AgentState:
        """迁移到 target；非法迁移抛 ValueError。返回新状态。"""
        if target == self._state:
            return self._state
        if not self.can_transit(target):
            raise ValueError(
                f"非法状态迁移: {self._state.value} → {target.value}"
                f"（允许: {sorted(s.value for s in _TRANSITIONS[self._state])}）"
            )
        self.history.append((self._state, target, reason))
        self._state = target
        return self._state

    def reset(self) -> None:
        self.history.append((self._state, AgentState.IDLE, "reset"))
        self._state = AgentState.IDLE
