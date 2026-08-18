"""教学链路表 — 主循环热插拔的「加载/卸载调度表」（v2.16 底座，v2 信号驱动修订）。

链路表 = step 序列；每个 step 声明激活期间要加载/卸载的组件：
  - tools:       本 step 允许暴露的【已有】工具名白名单（None = 继承默认阶段暴露）
  - prompt:      本 step 激活期间注入 system 的指令段（经 pre-step hook）
  - complete_on: 完成信号——"text"(默认，模型纯文本即完成) | "tool"(任意工具返回)
                 | "tool:{name}"(指定工具返回即完成)。引擎只监听声明的信号，
                 不懂教学语义。
  - on_outcome:  outcome 字符串 → 目标 step 的迁移表。outcome 来自工具结果的
                 结构化标记 [outcome:xxx]（如 ask_user 机械判定 correct/wrong/skip）。
                 引擎只透传字符串、照表迁移——"答错降难度"是数据行，不是引擎逻辑。
   - timeout_s / on_timeout: 本 step 时间预算与超时迁移（值老师定，倒计时是引擎机制）。
   - delay_s: 完成信号满足后停顿 N 秒再迁移（"讲解完 → 停 N 秒 → 自动出题"）。
              完成前归 timeout_s 管、完成后归 delay_s 管——时间轴不重叠。
   - loop: 本 step 最多进入次数（含首次）——真循环上限（"直到全对"= on_outcome
           自环 + loop 上限两行数据），保证引擎必然终止（无计数器不成立）。
   - next / on_fail / exit: 完成后的流转（on_fail 为通用兜底目标）。

引擎边界（ADR-21 v2）：纯机械转换器（信号→迁移），零教学观点。

生命周期（对齐三槽「任务结束清零」）：链路激活绑定单次 chat()，主循环任何退出
路径都经 finally 清零（含计时器取消），无残留；无链路时引擎零存在（自由模式不变）。

与三槽（docs/3_slot.md，ADR 裁定不做全量系统）的本质区别：
  三槽 = 模型运行时【动态生成/注册新工具】+ 风险槽位 + 任务生命周期清零；
  链路表 = 数据驱动的【已有工具】可见性白名单 + 信号驱动迁移，不涉及动态建工具，
           风险面小得多，是 plan/execute 阶段白名单的"更细粒度 + 数据驱动"版本。
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, field
from threading import Timer as _ThreadTimer  # 别名供测试替换，避免全局 mock 波及他处
from typing import Any

_COMPLETE_ON_RE = re.compile(r"^text$|^tool$|^tool:.+$")
_OUTCOME_RE = re.compile(r"\[outcome:([a-z_\-0-9]+)\]")


class ChainError(ValueError):
    """链路表结构非法——防御式设计：非法即异常，帮助调用方第一时间发现。"""


@dataclass
class ChainStep:
    id: str
    step: str  # 环节类型标签（自由字符串——引擎零教学观点，词汇表归教学层校验）
    tools: list[str] | None = None  # 工具白名单；None = 继承默认阶段暴露
    prompt: str | None = None
    next: str | None = None
    on_fail: str | None = None
    exit: bool = False
    complete_on: str | None = None  # "text"(默认) | "tool" | "tool:{name}"
    on_outcome: dict[str, str] | None = None  # outcome → 目标 step
    timeout_s: float | None = None  # 时间预算（秒，可为小数），None = 不限时
    on_timeout: str | None = None  # 超时迁移（缺省回退 on_fail）
    delay_s: float | None = None  # 完成信号满足后停顿 N 秒再迁移（教学节奏），None = 不停顿
    loop: int = 1  # 本 step 最多可被进入的次数（含首次）——真循环的上限，保证引擎必然终止


@dataclass
class Chain:
    id: str
    name: str
    entry: str
    steps: dict[str, ChainStep]  # 保序
    subject: str | None = None
    warnings: list[str] = field(default_factory=list)

    def ordered_steps(self) -> list[ChainStep]:
        return list(self.steps.values())


def _require_str(data: dict[str, Any], key: str, what: str) -> str:
    v = data.get(key)
    if not isinstance(v, str) or not v.strip():
        raise ChainError(f"{what}缺少合法字符串字段: {key}")
    return v.strip()


def _opt_str(data: dict[str, Any], key: str) -> str | None:
    v = data.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise ChainError(f"字段 {key} 应为字符串或 null，收到 {type(v).__name__}")
    return v.strip() or None


def parse_chain(data: dict[str, Any]) -> Chain:
    """校验并构造链路。结构非法 → ChainError；语义警告 → chain.warnings（当前引擎无教学词汇，仅结构校验）。"""
    if not isinstance(data, dict):
        raise ChainError("链路表必须是 object")
    chain_id = _require_str(data, "id", "链路")
    name = _require_str(data, "name", "链路")
    entry = _require_str(data, "entry", "链路")
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ChainError("链路必须至少声明一个 steps")
    subject = data.get("subject")
    if subject is not None and not isinstance(subject, str):
        raise ChainError("subject 应为字符串或 null")

    steps: dict[str, ChainStep] = {}
    warnings: list[str] = []
    for idx, raw in enumerate(raw_steps):
        if not isinstance(raw, dict):
            raise ChainError(f"steps[{idx}] 应为 object")
        sid = _require_str(raw, "id", f"steps[{idx}]")
        if sid in steps:
            raise ChainError(f"step id 重复: {sid}")
        stype = _require_str(raw, "step", f"steps[{idx}]")
        tools_raw = raw.get("tools")
        if tools_raw is not None:
            if not isinstance(tools_raw, list) or not all(isinstance(t, str) for t in tools_raw):
                raise ChainError(f"step {sid}: tools 应为字符串数组或 null")
        complete_on = raw.get("complete_on")
        if complete_on is not None:
            if not isinstance(complete_on, str) or not _COMPLETE_ON_RE.match(complete_on):
                raise ChainError(
                    f"step {sid}: complete_on 应为 text | tool | tool:{'{工具名}'}，收到 {complete_on!r}"
                )
        on_outcome = raw.get("on_outcome")
        if on_outcome is not None:
            if not isinstance(on_outcome, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in on_outcome.items()
            ):
                raise ChainError(f"step {sid}: on_outcome 应为 {outcome: 目标step} 字符串映射")
        timeout_s = raw.get("timeout_s")
        if timeout_s is not None:
            if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or timeout_s <= 0:
                raise ChainError(f"step {sid}: timeout_s 应为正数秒或 null")
        delay_s = raw.get("delay_s")
        if delay_s is not None:
            if isinstance(delay_s, bool) or not isinstance(delay_s, (int, float)) or delay_s <= 0:
                raise ChainError(f"step {sid}: delay_s 应为正数秒或 null")
        loop = raw.get("loop", 1)
        if isinstance(loop, bool) or not isinstance(loop, int) or loop < 1:
            raise ChainError(f"step {sid}: loop 应为 ≥1 的整数（本 step 最多进入次数）")
        steps[sid] = ChainStep(
            id=sid,
            step=stype,
            tools=tools_raw,
            prompt=_opt_str(raw, "prompt"),
            next=_opt_str(raw, "next"),
            on_fail=_opt_str(raw, "on_fail"),
            exit=bool(raw.get("exit", False)),
            complete_on=complete_on,
            on_outcome=on_outcome,
            timeout_s=float(timeout_s) if timeout_s is not None else None,
            on_timeout=_opt_str(raw, "on_timeout"),
            delay_s=float(delay_s) if delay_s is not None else None,
            loop=loop,
        )

    if entry not in steps:
        raise ChainError(f"entry「{entry}」不在 steps 中（可用: {sorted(steps)}）")
    for sid, s in steps.items():
        for ref_key in ("next", "on_fail", "on_timeout"):
            ref = getattr(s, ref_key)
            if ref is not None and ref not in steps:
                raise ChainError(f"step {sid}: {ref_key}「{ref}」引用不存在的 step")
        if s.on_outcome:
            for target in s.on_outcome.values():
                if target not in steps:
                    raise ChainError(f"step {sid}: on_outcome 目标「{target}」引用不存在的 step")

    return Chain(id=chain_id, name=name, entry=entry, steps=steps,
                 subject=subject, warnings=warnings)


def load_chain_yaml(path: str | os.PathLike) -> Chain:
    """从 YAML 文件加载链路表（顶层即链路 object）。"""
    import yaml

    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return parse_chain(data)


def parse_outcome(tool_results: list[str]) -> str | None:
    """从工具结果文本中提取结构化 outcome 标记（[outcome:xxx]，最后一次出现优先）。"""
    found: str | None = None
    for text in tool_results or []:
        for m in _OUTCOME_RE.finditer(text or ""):
            found = m.group(1)
    return found


class ChainRuntime:
    """链路运行时 — 信号驱动迁移 + 计时 + 每步执行日志。组件挂载状态的唯一真相源。

    线程模型（对齐 cancel_event 模式）：
      - 计时器回调只置 `_timeout_flag`（原子赋值），**状态变更只发生在主循环线程**
        ——`consume_timeout`/`transition` 由 _chat_loop 在轮次边界调用，天然线程安全。
      - 过期 step 的计时器回调是 no-op（校验当前 step id）。
    """

    def __init__(self, chain: Chain, known_tools: set[str] | frozenset = frozenset()) -> None:
        self.chain = chain
        self._current_id: str | None = None
        self._finished = False
        self._timeout_flag: str | None = None
        self._timer: _ThreadTimer | None = None
        self._delay_flag: str | None = None
        self._delay_timer: _ThreadTimer | None = None
        self._delay_until: float | None = None  # epoch 秒（前端倒计时基准），None = 不在停顿中
        self._delay_event: threading.Event | None = None  # 停顿到期事件（零轮询等待用，评审优化）
        self._visits: dict[str, int] = {}  # step → 进入次数（loop 上限的真循环计数）
        self._step_log: list[dict[str, Any]] = []
        self._step_started_at: float | None = None
        self.unknown_tools: list[str] = []
        declared = {
            t for s in chain.ordered_steps()
            for t in (s.tools or [])
        }
        for t in sorted(declared - set(known_tools)):
            self.unknown_tools.append(t)

    # ---------- 激活 / 当前步 ----------

    @property
    def active(self) -> bool:
        return self._current_id is not None

    def activate(self) -> None:
        """进入入口 step。重复激活幂等。"""
        if not self.active:
            self._current_id = self.chain.entry
            self._finished = False
            self._timeout_flag = None
            self._visits = {self.chain.entry: 1}
            self._log_step_start()
            self.start_timer()

    def current(self) -> ChainStep | None:
        if not self.active:
            return None
        return self.chain.steps[self._current_id]  # type: ignore[index]

    def current_tools(self) -> set[str] | None:
        step = self.current()
        if step is None or step.tools is None:
            return None
        return set(step.tools)

    def step_prompt(self) -> str | None:
        step = self.current()
        return step.prompt if step is not None else None

    # ---------- 完成信号（引擎只监听，不懂教学语义）----------

    def completion(self, produced_text: bool, tools_called: set[str]) -> bool:
        """按当前 step 声明的 complete_on 判定是否完成。"""
        step = self.current()
        if step is None:
            return False
        co = step.complete_on or "text"
        if co == "text":
            return produced_text
        if co == "tool":
            return bool(tools_called)
        return co[5:] in tools_called  # tool:{name}

    def required_tool(self) -> str | None:
        """complete_on 为 tool:{name} 时返回要求的工具名（用于未完成时的纠正注入）。"""
        step = self.current()
        if step is None:
            return None
        co = step.complete_on or "text"
        if co.startswith("tool:") and len(co) > 5:
            return co[5:]
        return None

    # ---------- 迁移（on_outcome 透传 / next / 超时 fallback / loop 上限）----------

    def _bounded_target(self, target: str) -> str | None:
        """loop 上限（A2 真循环）：目标 step 进入次数将达其 loop 声明上限时改走其 on_fail；
        无 on_fail 或兜底也已耗尽 → None（终止）。保证引擎必然终止——"直到全对"=
        on_outcome 自环 + loop 上限两行数据。"""
        t = self.chain.steps[target]
        if self._visits.get(target, 0) < t.loop:
            return target
        fb = t.on_fail
        if fb is None or self._visits.get(fb, 0) >= self.chain.steps[fb].loop:
            return None
        return fb

    def transition(self, outcome: str | None = None, timeout: bool = False) -> bool:
        """完成/超时后的迁移。返回 True=已推进（主循环继续），False=终步（返回文本）。

        优先级：超时 → on_timeout / on_fail / 终止；outcome → on_outcome 映射；否则 next。
        所有目标经 loop 上限守卫（超出即走目标 on_fail；无兜底 → loop-exhausted 终止）。
        """
        step = self.current()
        if step is None:
            return False
        if timeout:
            target = step.on_timeout or step.on_fail
            if target is None:
                self._finish(reason="timeout-end", timed_out=True)
                return False
            target = self._bounded_target(target)
            if target is None:
                self._finish(reason="loop-exhausted", timed_out=True)
                return False
            self._move(target, reason="timeout", timed_out=True)
            return True
        if outcome is not None and step.on_outcome and outcome in step.on_outcome:
            target = self._bounded_target(step.on_outcome[outcome])
            if target is None:
                self._finish(reason="loop-exhausted", outcome=outcome)
                return False
            self._move(target, reason=f"outcome:{outcome}", outcome=outcome)
            return True
        if step.exit or step.next is None:
            self._finish(reason="completed", outcome=outcome)
            return False
        target = self._bounded_target(step.next)
        if target is None:
            self._finish(reason="loop-exhausted", outcome=outcome)
            return False
        self._move(target, reason="completed", outcome=outcome)
        return True

    def _move(self, target: str, reason: str, outcome: str | None = None, timed_out: bool = False) -> None:
        self._log_step_end(reason, outcome=outcome, timed_out=timed_out)
        self._current_id = target
        self._visits[target] = self._visits.get(target, 0) + 1
        self._log_step_start()
        self.start_timer()

    def _finish(self, reason: str, outcome: str | None = None, timed_out: bool = False) -> None:
        self._log_step_end(reason, outcome=outcome, timed_out=timed_out)
        self._finished = True

    def advance(self) -> bool:
        """兼容旧 API：等价 transition(outcome=None, timeout=False)。"""
        return self.transition()

    def failover(self) -> bool:
        """兼容旧 API：直接走 on_fail；无兜底时终止链路。兜底目标同样受 loop 上限守卫。"""
        step = self.current()
        if step is None or step.on_fail is None:
            self.deactivate()
            return False
        target = self._bounded_target(step.on_fail)
        if target is None:
            self._finish(reason="loop-exhausted")
            return False
        self._move(target, reason="failover")
        return True

    # ---------- 计时器（回调只置 flag）----------

    def start_timer(self) -> None:
        step = self.current()
        if step is None or step.timeout_s is None:
            return
        self.cancel_timer()
        self._timeout_flag = None
        step_id = step.id
        budget = step.timeout_s

        def _fire() -> None:
            if self._current_id == step_id:  # 过期 step 的计时器 no-op
                self._timeout_flag = step_id

        timer = _ThreadTimer(budget, _fire)
        timer.daemon = True
        self._timer = timer
        timer.start()

    def cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def timeout_pending(self) -> bool:
        return self._timeout_flag is not None

    def consume_timeout(self) -> str | None:
        flag = self._timeout_flag
        self._timeout_flag = None
        return flag

    # ---------- 停顿计时器（delay_s：完成信号满足后停顿 N 秒再迁移）----------
    # 线程模型与 timeout 同构：回调只置 flag，状态迁移只在主循环线程。
    # 时间轴分工：timeout 管完成前、delay 管完成后——start_delay 会先取消 timeout
    # 计时器并清空其 flag（完成即预算使命结束），两者不重叠、不打架。

    def start_delay(self, seconds: float) -> None:
        step = self.current()
        if step is None:
            return
        self.cancel_delay()
        self.cancel_timer()  # 完成信号已满足：本步 timeout 预算使命结束
        self._timeout_flag = None
        self._delay_flag = None
        self._delay_event = threading.Event()
        step_id = step.id

        def _fire() -> None:
            if self._current_id == step_id:  # 过期 step 的计时器 no-op
                self._delay_flag = step_id
                self._delay_until = None
                if self._delay_event is not None:
                    self._delay_event.set()

        self._delay_until = time.time() + seconds
        timer = _ThreadTimer(seconds, _fire)
        timer.daemon = True
        self._delay_timer = timer
        timer.start()

    def cancel_delay(self) -> None:
        if self._delay_timer is not None:
            self._delay_timer.cancel()
            self._delay_timer = None
        self._delay_until = None
        self._delay_event = None

    def delay_pending(self) -> bool:
        return self._delay_flag is not None

    def wait_delay(self, timeout: float) -> None:
        """等待停顿到期（零轮询：event.wait；超时粒度与 cancel_event 响应保持一致）。"""
        if self._delay_event is not None:
            self._delay_event.wait(timeout)
        else:
            time.sleep(timeout)

    def consume_delay(self) -> str | None:
        flag = self._delay_flag
        self._delay_flag = None
        return flag

    # ---------- 执行日志（忠实可观测）----------

    def _log_step_start(self) -> None:
        step = self.current()
        if step is None:
            return
        self._step_started_at = time.time()
        self._step_log.append({
            "id": step.id,
            "step": step.step,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "completed_at": None,
            "reason": None,
            "outcome": None,
            "timed_out": False,
            "duration_s": None,
        })

    def _log_step_end(self, reason: str, outcome: str | None = None, timed_out: bool = False) -> None:
        if self._step_log and self._step_started_at is not None:
            rec = self._step_log[-1]
            rec["completed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            rec["reason"] = reason
            rec["outcome"] = outcome
            rec["timed_out"] = timed_out
            rec["duration_s"] = round(time.time() - self._step_started_at, 2)
        self._step_started_at = None

    @property
    def step_log(self) -> list[dict[str, Any]]:
        return list(self._step_log)

    # ---------- 生命周期清零 ----------

    def deactivate(self) -> None:
        """清零：取消计时器、清空当前步（组件随之卸载——hook/filter 读 active 即失效）。"""
        self.cancel_timer()
        self.cancel_delay()
        self._timeout_flag = None
        self._delay_flag = None
        self._current_id = None
        self._finished = False
        self._step_started_at = None

    def status(self) -> dict[str, Any]:
        step = self.current()
        return {
            "id": self.chain.id,
            "name": self.chain.name,
            "active": self.active,
            "current": step.id if step else None,
            "step": step.step if step else None,
            "delay_until": self._delay_until,
            "log": self.step_log,
        }
