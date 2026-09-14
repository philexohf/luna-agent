"""Agent 核心（引擎层）——领域无关的主循环与工具执行。

机制清单：
  - 消息循环：chat / _chat_locked / _chat_loop / _step（1 请求 + 其工具）
  - 流式生成与恢复：_stream_turn / _stream_turn_recover（上下文超限 prune+压缩重试）
  - 消息一致性：_repair_* / _purge_orphan_tools / _strip_orphan_calls
  - 上下文管理：_outbound_messages / _prune_tool_outputs / _trim_history（LLM 压缩对象由装配层注入）
  - 工具执行：_execute_tool（白名单防线 / doom-loop veto / 审批状态经钩子外接）
  - 流程编排（声明式流程表）：set_chain / clear_chain / _chain_* 集成
  - hook 热插拔注册表：add/remove_step_hook / add/remove_tool_hook

领域装配由子类（应用层）完成，经接缝注入：
  - tools 属性（抽象）、system_prompt 属性
  - _persist_turn / _on_turn_start / _on_turn_end / _on_context_reset / _on_chain_end
  - _on_confirm_enter / _on_confirm_exit / _trace_event / _phase_denied_message

── 接缝契约（Assembly Contract，v2.27 显式化）──
引擎的稳定接口 = 公开方法 + 下列三类接缝，其余均为内部实现。
  1. 模板方法钩子（一级接缝，子类覆写，默认 no-op）：
     _persist_turn / _on_turn_start / _on_turn_end / _on_context_reset / _on_chain_end /
     _on_confirm_enter / _on_confirm_exit / _trace_event / _phase_denied_message
  2. 装配层特权（二级接缝，by design 只给装配层）：
     - install_builtin_hook(when, name, fn)：注册框架保留 hook
       （reflect/rollback/audit，_PROTECTED_HOOK_NAMES）——add_step_hook 对这些名字拒绝，
       装配层必须走本入口，不得直写 _step_hooks_pre/_step_hooks_post 字典；
     - _trim_history(allow_llm=False)：恢复会话路径裁剪（只裁剪不 LLM 压缩）。
  3. 数据契约：StepResult（step hook 回调参数类型；字段变更须同步装配层——
     兼容别名 _StepResult 保留至无消费方）。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from .audit import AuditLogger
from .events import Event, EventBus, EventType
from .logging_setup import setup_logger
from .messages import (
    content_text, has_image, is_image_part, is_valid_image_url, strip_legacy_images,
)
from .meter import Meter
from .orchestration import Chain, ChainRuntime, parse_outcome
from .tools import TodoList, is_failed_result, set_tool_cancel

# 内置 hook 保留键：框架拥有（reflect/rollback/audit），外部覆盖/移除会与配置双通道漂移
_PROTECTED_HOOK_NAMES = ("reflect", "rollback", "audit")

# 工具参数 JSON 解析失败文案（v2.29）：解析失败**不得静默退化成空 dict**——下游
# validate({}) 会报「缺少 xxx」，把「输出被长度上限截断」误报成「模型漏传参数」，
# 模型据此整段重写、长参数更容易二次触顶（2026-09-14 真实事故：画系统架构图，
# render 参数在 1941 字符处断在 `ax.add_patch(F`，日志 finish_reason=length）。
# 文案必须同时说清「不是你漏传参数」与「怎么改」，否则模型无从自查。
_ARGS_BROKEN_HINT = (
    "工具参数不是完整 JSON（{detail}）——这通常是**输出被长度上限截断**，不是你漏传参数。"
    "本次调用未执行。请重新发起这次调用并把参数压短：去掉注释与空行、合并重复语句；"
    "内容确实很长时，拆成多次调用分步完成。"
)

# tool:{name} 步纠错循环上限：连续纯文本/重复输出达到上限即走 on_fail 兜底迁移，
# 不把 step 超时整段烧在无效纠正上（实测模型连发 10+ 轮重复文本直至 90s 超时）
_CHAIN_MAX_TOOL_CORRECTIONS = 3

# 流程停顿（delay_s）等待粒度：轮次内阻塞等 delay flag（零轮询 event.wait(timeout)，
# 超时粒度兼顾 cancel_event 响应延迟），SSE 通道不断开，前端靠 chain 事件的 delay_until 显示倒计时
_CHAIN_DELAY_POLL_S = 0.5


def _is_chain_command(user_message: str, phrase: str) -> bool:
    """链路口令完整词匹配（v2.21）：剥除空白/引号/括号等装饰与句尾标点后整体等于口令。

    防误触：用户问「「退出链路」是什么意思？」只含口令子串，不触发链路操作；
    带标点的精确口令（如「退出链路。」）仍正常触发。
    """
    norm = re.sub(r"[\s\u3000「」『』\"'“”‘’【】()（）\[\]〈〉<>《》]+", "", user_message)
    return norm.rstrip("。.!！?？，,、～~…·") == phrase


@dataclass
class StepResult:
    """单个 step（1 次 LLM 请求 + 其工具执行）的结果。

    接缝契约类型（v2.27 公开化）：step hook 回调参数——字段变更须同步装配层
    （teaching 的 reflect/rollback 钩子签名依赖本类型）。
    """

    text: str
    tool_calls: dict[int, dict[str, Any]]
    run_failure: str | None
    finish_reason: str = ""
    tool_results: list[str] = None  # type: ignore[assignment]  # 本 step 工具结果文本（流程 outcome 解析用）
    tool_statuses: list[tuple[str, str, str]] = None  # type: ignore[assignment]  # (工具名, 终态, 结果概要)——anomaly 反思触发源，与 tool_calls 顺序对齐

    def __post_init__(self):
        if self.tool_results is None:
            self.tool_results = []
        if self.tool_statuses is None:
            self.tool_statuses = []


# 兼容别名（v2.27 公开化前的旧名；保留至无消费方后删除）
_StepResult = StepResult


class AgentCore:
    """领域无关的 Agent 主循环核心（Phase B P4，2026-08-19）。

    应用层子类负责：工具装配与可见性（tools 属性）、系统提示（system_prompt）、
    以及全部接缝钩子的领域实现。本类不含任何领域专属词汇与逻辑。
    """

    def __init__(
        self,
        *,
        llm,
        agent_root: str,
        user_id: str = "default",
        max_turns: int = 6,
        max_debug_rounds: int = 3,
        debug_retry_enabled: bool = True,
        doom_loop_threshold: int = 3,
        max_history_chars: int = 0,
        compression_enabled: bool = True,
        compression_keep_recent: int = 6,
        tools_enabled: bool = True,
        meter_db: str = "meter.db",
        meter_enabled: bool = True,
        audit_db: str = "meter.db",
        audit_enabled: bool = True,
        audit_keep_days: int = 30,
        log_dir: str = "logs",
        log_file: str = "luna_agent.log",
        log_level: str = "INFO",
        log_enabled: bool = True,
    ) -> None:
        self.llm = llm
        self.agent_root = agent_root
        self.user_id = user_id
        self.events = EventBus()
        # 澄清通道（v2.22 elicitation）：装配层注入（web=SSE 弹卡 / CLI=stdin）；
        # 引擎 request_clarification 复用，工具执行中信息不足时主动提问而非瞎猜
        self._ask_callback = None
        # 中断标记（v2.23）：真正取消路径写入模型可见的 system 消息（幂等，每轮复位）
        self._interrupt_marked = False
        # token 账本（v2.23）：首个请求的 prompt_tokens = 系统固定开销基线（压缩触发增量口径）
        self._prefill_baseline: int | None = None
        # 主对话 usage 快照（v2.27 评审 P2-2）：后台 LLM 调用（压缩/画像合成）与主对话
        # 共享 llm.last_usage 会污染压缩判定——每次主请求流结束单独快照，账本只读它
        self._main_usage = None
        # Steer 注入（v2.23，对齐 Codex pending-input）：turn 活跃时用户消息入队，
        # 采样边界 drain 并入历史（顺序保持）——替代"同用户新消息=放弃旧流"
        self._pending_inputs: list[str] = []
        self._inputs_lock = threading.Lock()
        self._turn_active = False

        # 工具级 hook（热插拔）：pre 返回非空文本 = veto（工具不执行）；post 观察/记录。
        # 安全关键机制（doom-loop / 路径拦截）内联不可拔；策略机制走 hooks。
        self._tool_hooks_pre: dict[str, Callable[[str, dict[str, Any]], str | None]] = {}
        self._tool_hooks_post: dict[str, Callable[[str, dict[str, Any], str], None]] = {}

        self.max_turns = int(max_turns)
        self.max_debug_rounds = int(max_debug_rounds)
        self.debug_retry_enabled = bool(debug_retry_enabled)
        self.doom_loop_threshold = int(doom_loop_threshold)
        # doom-loop 检测：最近工具调用历史，连续 threshold 次同工具同参数 → veto
        self._tool_call_history: deque[tuple[str, str]] = deque(maxlen=10)
        # veto 前置纠正：doom-loop 拦截后，下一次 LLM 请求前注入的 system 纠正指令
        self._pending_correction: str | None = None
        # 输入排队：chat() 全程持锁——并发/排队请求串行化，消息顺序 = 到达顺序
        self._chat_lock = threading.Lock()
        # 主循环 hook + 热插拔（命名注册表）：pre = 请求前（返回纠正文本则注入）；post = step 完成后
        self._step_hooks_pre: dict[str, Callable[[int], str | None]] = {}
        self._step_hooks_post: dict[str, Callable[[StepResult, int], None]] = {}

        self.max_history_chars = int(max_history_chars)
        self.compression_enabled = bool(compression_enabled)
        self._compression_keep_recent = int(compression_keep_recent)
        # 压缩对象由装配层注入（duck-typed：summarize(to_summarize, prior_summary=...) -> str）
        self._compressor: Any = None

        # 流量计量与审计（引擎通用基础设施）
        self._meter = Meter(os.path.join(self.agent_root, meter_db), enabled=meter_enabled)
        self.llm.usage_callback = lambda rec: self._meter.record(rec, user_id=self.user_id)
        self._audit = AuditLogger(
            os.path.join(self.agent_root, audit_db),
            enabled=audit_enabled,
            keep_days=int(audit_keep_days),
            user_id=self.user_id,
        )
        # v2.26 评审（方案 B）：审计改消费 TOOL_DONE 事件的 status（权威判定来自
        # _tool_status，覆盖 interrupted/veto 等全部路径）——post_tool_hook 不再挂载。
        # "audit" 保留键语义不变：外部仍不可注册/覆盖该 hook 名。
        self._audit.subscribe(self.events)

        self.logger = setup_logger(
            self.agent_root,
            log_dir=log_dir,
            log_file=log_file,
            level=log_level,
            enabled=log_enabled,
        )

        self.todo_list = TodoList()
        self._tools_enabled = bool(tools_enabled)

        self._chain: ChainRuntime | None = None  # 流程编排运行时（声明式流程表）
        self._chain_text_parts: list[str] = []
        self._chain_corr_step: str | None = None
        self._chain_corr_count = 0
        self._chain_last_text = ""

        self.messages: list[dict[str, Any]] = []
        # 压缩状态（outbound view 分离）：canonical 历史永不裁剪，压缩只推进边界 + 折叠摘要
        self._compaction_summary = ""
        self._compaction_boundary = 0
        self._pruned_tools: set[int] = set()

        # 领域装配由子类完成：tools 属性 / system_prompt / 接缝钩子
        self.system_prompt: str = ""
        self._all_tools: list = []
        self.tool_map: dict = {}

    # ---------- 接缝钩子（子类覆写；默认 no-op）----------

    @property
    def tools(self) -> list:
        """当前暴露的工具集（抽象：由装配层实现可见性规则）。"""
        raise NotImplementedError

    def _mark_interrupted(self) -> None:
        """中断标记（v2.23，对齐 Codex 中断可见性）：真正取消时写入模型可见的
        system 消息（幂等）——模型下一轮/恢复后知道上轮为何中断，不困惑。
        Steer 注入不触发（旧流继续，非中断）。"""
        if self._interrupt_marked:
            return
        self._interrupt_marked = True
        self.messages.append({
            "role": "system",
            "content": "[对话中断] 上一轮响应被中断（取消/超时）。请基于已有上下文继续，不要重复此前已完成的操作。",
        })
        self.logger.info("已写入中断标记（模型可见）")

    def _persist_turn(self) -> None:
        """每轮 chat 结束落盘（会话持久化由装配层实现）。"""

    def _on_turn_start(self) -> None:
        """收到用户消息后的装配钩子（工作状态迁移/事件追踪等）。"""

    def _on_turn_end(self) -> None:
        """本轮结束的装配钩子（回到空闲态/事件发布/画像合成等）。"""

    def _on_context_reset(self) -> None:
        """对话上下文重置的装配钩子（状态机等外置状态同步）。"""

    def _on_chain_end(self, log: list[dict[str, Any]]) -> None:
        """流程结束回写钩子（执行日志落应用层领域存储，默认不落）。"""

    def _on_confirm_enter(self, name: str) -> None:
        """交互确认工具进入待确认态的装配钩子。"""

    def _on_confirm_exit(self, name: str) -> None:
        """交互确认工具执行完毕的装配钩子。"""

    def _trace_event(self, event_type: str, summary: str, detail: dict[str, Any] | None = None, surface: str = "") -> None:
        """事件追踪钩子（应用层追踪器，默认不追踪）。"""

    def _phase_denied_message(self, name: str) -> str:
        """非流程场景下工具被拒的文案（装配层可覆盖为带模式的版本）。"""
        return f"工具 {name} 当前不可用。请改用当前可用的工具。"

    def _tool_surface(self, name: str) -> str:
        """工具调用的表面归类（供事件追踪；装配层可覆盖为领域化分类）。"""
        if name in ("read", "grep", "list", "run", "edit", "write"):
            return "code"
        if name.startswith("memory_"):
            return "memory"
        return "chat"

    def request_clarification(self, question: str, options: list[str] | None = None) -> str:
        """引擎通用澄清协议（v2.22，elicitation 思想）：工具执行中信息不足时主动向用户提问。

        复用装配层注入的 ask 通道（web=SSE 弹卡 / CLI=stdin）——与 ask_user 工具
        同一通道；本方法供引擎工具（run/read 等）在参数含糊/缺失时澄清，不依赖模型
        自主判断。无通道时返回空串（调用方按参数错误处理）。返回用户回答文本。
        """
        cb = self._ask_callback
        if cb is None:
            return ""
        try:
            result = cb(question, options or [], False, False)
        except Exception:  # noqa: BLE001 - 澄清失败不阻断工具执行
            self.logger.warning("澄清提问失败（%s）", question[:40])
            return ""
        if isinstance(result, dict):
            return str(result.get("answer", "") or "")
        return str(result or "")

    def is_turn_active(self) -> bool:
        """当前是否有进行中的对话轮（Steer 注入判定：server 据此决定注入 vs 新轮）。"""
        return self._turn_active

    def steer_input(self, message: str, images: list[str] | None = None) -> bool:
        """Steer 注入（v2.23）：turn 活跃时将用户消息入队，采样边界并入历史。

        调用方保证 turn 活跃（is_turn_active 判定后调用）。返回 True 表示已入队。
        v2.24：images 为 data URL 列表（视觉模型），与文本一起组装为 user 消息 parts。
        """
        content = self._build_user_content(message, images)
        with self._inputs_lock:
            self._pending_inputs.append(content)
        self.logger.info("Steer 注入入队（当前队列 %d 条）", len(self._pending_inputs))
        return True

    def _current_model_name(self) -> str:
        """当前生效模型名（防御：测试替身 LLM 可能没有 config）。"""
        cfg = getattr(self.llm, "config", None)
        if cfg is None:
            return ""
        fn = getattr(cfg, "effective_model", None)
        if fn is None:
            return ""
        try:
            return str(fn() or "")
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _model_supports_images(model_name: str) -> bool:
        """视觉能力约定：模型名含 "vision"（DeepSeek deepseek-v4-flash-vision-exp 等）。

        Route 按 provider 维度配置、无法表达单模型能力，此处按模型名约定判断
        （覆盖 DeepSeek/豆包等多模态模型均含 vision 字样的通用惯例）。
        """
        return "vision" in str(model_name or "").lower()

    @staticmethod
    def _build_user_content(message: str, images: list[str] | None) -> Any:
        """组装 user 消息 content：无图=纯文本；有图=parts 数组（text + image_url）。

        DeepSeek 限制图片仅限 user 消息——本方法只在用户入口调用，天然合规。
        """
        if not images:
            return message
        parts: list[dict[str, Any]] = []
        if message:
            parts.append({"type": "text", "text": message})
        for url in images:
            parts.append({"type": "image_url", "image_url": {"url": url}})
        return parts

    def _drain_pending_inputs(self) -> None:
        """采样边界 drain：把排队中的 Steer 消息逐条并入历史（先入先出）。"""
        with self._inputs_lock:
            pending = list(self._pending_inputs)
            self._pending_inputs.clear()
        for msg in pending:
            self.messages.append({"role": "user", "content": msg})
            text = content_text(msg)
            self._trace_event("user_msg", text[:200], {"length": len(text), "steered": True})
            self.logger.info("Steer 消息已并入历史（采样边界）")

    # ---------- 流程编排（声明式流程表集成）----------

    def set_chain(self, chain: Chain) -> None:
        """激活流程表：校验工具名 + 挂载 step prompt hook + 进入入口 step。

        组件加载语义 = 当前 step 的工具可见性（tools 属性过滤）+ 指令注入（pre-step hook）。
        推进由主循环按 step 声明的信号完成（complete_on/on_outcome/超时），
        流程生命周期绑定单次 chat()，任何退出路径都由 _chat_loop 的 finally 清零。
        """
        if self._chain is not None and self._chain.active:
            self.clear_chain()
        runtime = ChainRuntime(chain, known_tools=frozenset(self.tool_map))
        for w in chain.warnings:
            self.logger.warning("流程 %s: %s", chain.id, w)
        for t in runtime.unknown_tools:
            self.logger.warning("流程 %s 声明工具 %s 不在注册表，永不暴露", chain.id, t)
        self._chain = runtime
        self._chain_text_parts = []
        self._chain_corr_step = None
        self._chain_corr_count = 0
        self._chain_last_text = ""
        runtime.activate()
        self.add_step_hook("pre", self._chain_prompt_hook, name="chain-step")
        self._audit.record("chain_start", target=chain.id, detail={"name": chain.name, "entry": chain.entry})
        self.logger.info("流程激活: %s（%s）→ 入口 %s", chain.id, chain.name, chain.entry)

    def clear_chain(self) -> None:
        """卸载流程组件（工具过滤 + prompt hook + 计时器 + 当前步），生命周期清零。

        结束前把执行日志经 _on_chain_end 回写（应用层领域存储）+ audit 落库。幂等。"""
        if self._chain is not None:
            log = self._chain.step_log
            if log:
                try:
                    self._on_chain_end(log)
                except OSError as e:
                    self.logger.warning("流程执行日志回写失败: %s", e)
            self._audit.record("chain_end", target=self._chain.chain.id,
                               detail={"steps": len(log)})
            self._chain.deactivate()
            self._chain = None
        self.remove_step_hook("pre", "chain-step")
        self._chain_corr_step = None
        self._chain_corr_count = 0
        self._chain_last_text = ""

    def purge_system_messages(self) -> None:
        """删除 role=system 的链路管理消息（链路提示/纠正），保留对话与压缩摘要。

        软链路切换（2026-08-21）：切换链路保留项目对话上下文，仅清除旧链路注入的
        system 提示（毒化源）。压缩摘要（[上下文摘要）/执行自检（[执行自检）是早期
        对话的持久化表示（v2.21 起保留），一并删除会导致长对话早期内容永久丢失，
        与「对话保留」承诺矛盾。system_prompt 本体单独传不入历史，不受影响。
        """
        self.messages = [
            m
            for m in self.messages
            if m.get("role") != "system"
            or str(m.get("content", "")).startswith(("[上下文摘要", "[执行自检"))
        ]

    def chain_status(self) -> dict[str, Any] | None:
        """当前流程状态（未激活返回 None；含每步执行日志）。"""
        return self._chain.status() if self._chain is not None else None

    def _chain_prompt_hook(self, _turn_idx: int) -> str | None:
        """pre-step hook：流程活跃时返回当前 step 的指令段（无则 None，不注入）。

        附机械生成的白名单提示（来自 step.tools 数据）——模式提示里的工具清单不适用于
        流程环节，模型在只读模式下会被它误导、只写文本不调工具（实测教训）。
        """
        if self._chain is None or not self._chain.active:
            return None
        step = self._chain.current()
        if step is None:
            return None
        prompt = step.prompt or ""
        if step.tools:
            prompt += (
                f"\n\n【工具白名单】本环节仅可用: {', '.join(step.tools)}"
                "（其他工具调用会被拒绝；模式提示中的工具清单不适用于当前流程环节，以本白名单为准。"
                "若用户明确要求使用其他工具，提示他可回复「跳出环节」推进下一步或「退出链路」结束链路）。"
            )
        return prompt or None

    def _chain_advance_after_text(self) -> bool:
        """兼容旧 API：纯文本完成 → transition()。新主循环走 completion/transition。"""
        if self._chain is None or not self._chain.active:
            return False
        return self._chain.transition()

    def _chain_audit_step(self, step_id: str, reason: str, outcome: str | None = None) -> None:
        self._audit.record("chain_step", target=step_id, outcome=outcome or "ok",
                           detail={"reason": reason})

    def _chain_notify(self, on_chain: Callable[[dict | None], None] | None) -> None:
        """流程状态变化通知（步骤迁移 / 聊天收尾）——可选回调，无流程时零调用。"""
        if on_chain is not None:
            on_chain(self.chain_status())

    def _chain_final_text(self) -> str:
        """流程结束时的收尾文本：已产出文本的累积；空则给中性提示。"""
        parts = [p for p in getattr(self, "_chain_text_parts", []) if p and p.strip()]
        return "\n\n".join(parts) if parts else "（流程完成）"

    # ---------- hook 热插拔注册表 ----------

    @staticmethod
    def _hook_key(fn: Callable[..., Any], name: str | None, target: dict) -> str:
        """hook 身份：显式 name 优先；否则用函数名；匿名函数自动编号。"""
        if name:
            return name
        fn_name = getattr(fn, "__name__", "")
        if fn_name and fn_name != "<lambda>":
            return fn_name
        return f"hook-{len(target)}"

    def add_step_hook(self, when: str, fn: Callable[..., Any], name: str | None = None) -> Callable[[], bool]:
        """注册主循环 hook。返回 disposer（调用即卸载，幂等）。内置名受保护。"""
        if name in _PROTECTED_HOOK_NAMES:
            raise ValueError(f"内置 hook 名称受保护（{name}）——框架拥有，不可热插拔覆盖")
        if when == "pre":
            target = self._step_hooks_pre
        elif when == "post":
            target = self._step_hooks_post
        else:
            raise ValueError(f"未知 hook 阶段: {when}（可选 pre / post）")
        key = self._hook_key(fn, name, target)
        target[key] = fn
        return lambda: (target.pop(key, None) is not None) if target.get(key) is fn else False

    def install_builtin_hook(self, when: str, name: str, fn: Callable[..., Any]) -> None:
        """装配层特权入口（v2.27 接缝契约显式化）：安装框架保留 hook
        （reflect/rollback/audit）。仅装配层调用；其他名字一律拒绝——
        热插拔注册请走 add_step_hook（对保留名同样拒绝）。
        """
        if name not in _PROTECTED_HOOK_NAMES:
            raise ValueError(f"install_builtin_hook 仅接受框架保留名 {_PROTECTED_HOOK_NAMES}，收到: {name}")
        if when == "pre":
            self._step_hooks_pre[name] = fn
        elif when == "post":
            self._step_hooks_post[name] = fn
        else:
            raise ValueError(f"未知 hook 阶段: {when}（可选 pre / post）")

    def remove_step_hook(self, when: str, name: str) -> bool:
        """运行时卸载 step hook。内置名受保护。"""
        if name in _PROTECTED_HOOK_NAMES:
            raise ValueError(f"内置 hook 名称受保护（{name}）——框架拥有，不可热插拔移除")
        if when == "pre":
            return self._step_hooks_pre.pop(name, None) is not None
        if when == "post":
            return self._step_hooks_post.pop(name, None) is not None
        raise ValueError(f"未知 hook 阶段: {when}（可选 pre / post）")

    def add_tool_hook(self, when: str, fn: Callable[..., Any], name: str | None = None) -> Callable[[], bool]:
        """注册工具级 hook：pre 返回非空文本 = veto；post 观察/记录。内置名受保护。"""
        if name in _PROTECTED_HOOK_NAMES:
            raise ValueError(f"内置 hook 名称受保护（{name}）——框架拥有，不可热插拔覆盖")
        if when == "pre":
            target = self._tool_hooks_pre
        elif when == "post":
            target = self._tool_hooks_post
        else:
            raise ValueError(f"未知 hook 阶段: {when}（可选 pre / post）")
        key = self._hook_key(fn, name, target)
        target[key] = fn
        return lambda: (target.pop(key, None) is not None) if target.get(key) is fn else False

    def remove_tool_hook(self, when: str, name: str) -> bool:
        """运行时卸载工具级 hook。内置名受保护。"""
        if name in _PROTECTED_HOOK_NAMES:
            raise ValueError(f"内置 hook 名称受保护（{name}）——框架拥有，不可热插拔移除")
        if when == "pre":
            return self._tool_hooks_pre.pop(name, None) is not None
        if when == "post":
            return self._tool_hooks_post.pop(name, None) is not None
        raise ValueError(f"未知 hook 阶段: {when}（可选 pre / post）")

    # ---------- 流式生成 ----------

    def _stream_turn(
        self, on_text: Callable[[str], None], allow_tools: bool = True,
        on_reason: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[dict[int, dict[str, Any]], str, str, str]:
        """发起一次 LLM 调用，流式收集文本、tool_calls、reasoning 与 finish_reason。"""
        # 轮中防御（v2.28 修复）：压缩只在用户轮次开头触发——长 agentic 单轮内多 step
        # 累积的超长工具结果也可能突破预算（本地 16K 小窗口尤甚；ollama 静默截断不报错，
        # _stream_turn_recover 的超限恢复永不触发 → 进度条涨到 100% 且不回落）。
        # 每个请求前静默自查：超限即 prune/LLM 压缩（无「整理历史」提示，仅在真超限时花一次摘要）。
        self._trim_history(allow_llm=True)
        self._repair_messages()
        outbound = self._repair_list(list(self._outbound_messages()))
        messages = [{"role": "system", "content": self.system_prompt}, *outbound]
        tools = [t.schema() for t in self.tools] if (allow_tools and self._tools_enabled) else None
        response = self.llm.chat_stream(messages, tools=tools)
        tool_calls: dict[int, dict[str, Any]] = {}
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        finish_reason = ""
        for chunk in response:
            if cancel_event is not None and cancel_event.is_set():
                self.logger.info("对话已取消（流式响应中断）")
                break
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            if getattr(choice, "finish_reason", None):
                finish_reason = str(choice.finish_reason)
            delta = choice.delta
            if delta.content:
                text_parts.append(delta.content)
                on_text(delta.content)
            # reasoning 双字段兼容：deepseek 系用 reasoning_content（多轮需原样回传，否则 400）；
            # ollama/qwen3 的 OpenAI 兼容层用 reasoning（2026-09-01 实测 delta.reasoning）——
            # 只认单字段会导致本地模型思考内容丢失、前端无「思考中」折叠条
            reasoning_text = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
            if reasoning_text:
                reasoning_parts.append(reasoning_text)
                if on_reason is not None:
                    on_reason(reasoning_text)
            if getattr(delta, "tool_calls", None):
                for tc in delta.tool_calls:
                    slot = tc.index
                    entry = tool_calls.setdefault(slot, {"id": "", "name": "", "arguments": ""})
                    if tc.id and not entry["id"]:
                        entry["id"] = tc.id
                    if tc.function and tc.function.name and not entry["name"]:
                        entry["name"] = tc.function.name
                    if tc.function and tc.function.arguments:
                        entry["arguments"] += tc.function.arguments
        if finish_reason == "length":
            self.logger.warning("LLM 输出被 max_tokens 截断（finish_reason=length）")
        # 主对话 usage 快照（v2.27 P2-2）：流结束（含取消提前 break）即快照——
        # 后台任务随后覆盖 llm.last_usage 不再影响 token 账本
        self._main_usage = getattr(self.llm, "last_usage", None)
        return tool_calls, "".join(text_parts), finish_reason, "".join(reasoning_parts)

    def _is_context_overflow_error(self, exc: Exception) -> bool:
        """判定 provider 错误是否为上下文超限类（可恢复：prune+压缩后重试）。"""
        text = f"{type(exc).__name__} {exc}".lower()
        return any(k in text for k in (
            "context_length_exceeded",
            "maximum context",
            "context length",
            "too many tokens",
            "exceeds token",
            "insufficient context",
        ))

    def _stream_turn_recover(
        self, on_text: Callable[[str], None], allow_tools: bool = True,
        on_reason: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[dict[int, dict[str, Any]], str, str, str]:
        """_stream_turn + 上下文超限恢复闭环。"""
        try:
            return self._stream_turn(on_text, allow_tools=allow_tools, on_reason=on_reason, cancel_event=cancel_event)
        except Exception as exc:  # noqa: BLE001 - 恢复闭环：超限类重试，其余上抛
            if not self._is_context_overflow_error(exc):
                raise
            if cancel_event is not None and cancel_event.is_set():
                raise  # 已取消：不再为恢复消耗请求
            self.logger.warning("上下文超限错误（%s），尝试 prune+压缩后重试一次", type(exc).__name__)
            before_boundary = self._compaction_boundary
            summary_before = self._compaction_summary
            freed = self._prune_tool_outputs()
            self._trim_history(on_text, allow_llm=True, force=True)
            advanced = (
                freed > 0
                or self._compaction_boundary > before_boundary
                or self._compaction_summary != summary_before
            )
            if not advanced:
                self.logger.warning("恢复未推进（无可清理内容），原错误上抛")
                raise
            return self._stream_turn(on_text, allow_tools=allow_tools, on_reason=on_reason, cancel_event=cancel_event)

    def _inject_correction(self, text: str) -> None:
        """注入 system 纠正/引导消息（统一入口：doom-loop 纠正 / 强制收尾 / 调试重试）。"""
        self.messages.append({"role": "system", "content": text})

    def _append_assistant(self, text: str, tool_calls: dict[int, dict[str, Any]], reasoning: str = "") -> None:
        valid = [tc for tc in tool_calls.values() if tc["id"] and tc["name"]]
        if not (text and text.strip()) and not valid:
            self.logger.warning("跳过空 assistant 消息（无文本且无有效 tool_calls）")
            return
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": text or None}
        # 思考模型（deepseek v4）要求：assistant 消息的 reasoning_content 多轮对话原样回传，
        # 否则 400。仅当本轮确实收到推理内容才写入该字段——非思考模型天然无此字段，不受影响。
        if reasoning:
            assistant_msg["reasoning_content"] = reasoning
        if valid:
            assistant_msg["tool_calls"] = [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {"name": tc["name"], "arguments": tc["arguments"]},
                }
                for tc in valid
            ]
        self.messages.append(assistant_msg)

    def _append_tool_results(
        self,
        tool_calls: dict[int, dict[str, Any]],
        on_tool: Callable[[str, str, str, str], None] | None = None,
        on_todo: Callable[[list[dict]], None] | None = None,
        on_tool_start: Callable[[str, str, str], None] | None = None,
        cancel_event: threading.Event | None = None,
        on_image: Callable[[str, list[str]], None] | None = None,
    ) -> tuple[list[tuple[str, str]], str | None, list[tuple[str, str, str]]]:
        """执行工具并把结果追加进消息历史。

        返回 (结果摘要列表, run_失败错误信息, 工具终态三元组列表 (name, status, 结果概要))。
        statuses 与 tool_calls 顺序一一对应（interrupted 也占位）——anomaly 反思与摘要对齐用。
        """
        results: list[tuple[str, str]] = []
        statuses: list[tuple[str, str, str]] = []
        run_failure: str | None = None
        for tc in tool_calls.values():
            if not tc["id"] or not tc["name"]:
                continue
            tcid = tc["id"]
            name = tc["name"]
            # 参数解析（v2.29）：解析失败不再静默当成 {}，否则下游 validate({}) 把
            # 「参数被截断」报成「缺少 xxx」，模型会整段重写（见 _ARGS_BROKEN_HINT）。
            raw_args = tc["arguments"]
            args_error = ""
            arguments: dict[str, Any] = {}
            if isinstance(raw_args, dict):  # 已解析的 dict（内部调用方直传）
                arguments = raw_args
            elif raw_args:
                try:
                    arguments = json.loads(raw_args)
                except (json.JSONDecodeError, TypeError) as exc:
                    args_error = _ARGS_BROKEN_HINT.format(detail=exc)
            if not isinstance(arguments, dict):
                arguments = {}
            args_str = json.dumps(arguments, ensure_ascii=False) if arguments else "{}"

            if cancel_event is not None and cancel_event.is_set():
                # 停止路径：不执行，补中断结果保持历史结构完整
                self.messages.append({"role": "tool", "tool_call_id": tcid, "content": "interrupted by user"})
                if on_tool:
                    on_tool(tcid, name, args_str, "interrupted")
                self.events.emit(Event(EventType.TOOL_DONE, {
                    "id": tcid, "name": name, "args": args_str, "result": "", "status": "interrupted",
                }))
                results.append((name, "interrupted by user"))
                statuses.append((name, "interrupted", ""))
                self.logger.info("工具 %s 未执行（已停止，补中断结果）", name)
                continue

            if on_tool_start:
                on_tool_start(tcid, name, args_str)
            self.events.emit(Event(EventType.TOOL_START, {"id": tcid, "name": name, "args": args_str}))

            if args_error:
                # 参数半截 → 跳过执行，回一条指向真因的结果（前缀仍为「参数错误: 」，
                # 终态判定与审计口径不变）
                self.logger.warning("工具 %s 参数无法解析，跳过执行：%s", name, args_error)
                result = f"参数错误: {args_error}"
            else:
                result = self._execute_tool(name, arguments, cancel_event=cancel_event)
            status = self._tool_status(result)
            statuses.append((name, status, result[:150]))

            if on_tool:
                on_tool(tcid, name, args_str, status)
            # 绘图产物：结果里的 /data/generated/ 图像直接推送前端渲染
            if on_image:
                urls = re.findall(r"!\[[^\]]*\]\((/data/generated/[^)\s]+)\)", result)
                if urls:
                    on_image(tcid, urls)
            self.events.emit(Event(EventType.TOOL_DONE, {
                "id": tcid, "name": name, "args": args_str, "result": result[:300], "status": status,
            }))

            self.messages.append({"role": "tool", "tool_call_id": tc["id"], "content": result})
            results.append((name, result[:300]))
            if tc["name"] == "todo_write" and on_todo:
                on_todo(self.todo_list.items)
                self.events.emit(Event(EventType.TODO_CHANGE, {"items": self.todo_list.items}))
            if name == "run" and self._is_run_failure(result):
                run_failure = run_failure or result
        return results, run_failure, statuses

    @staticmethod
    def _tool_status(result: str) -> str:
        """工具结果终态判定：失败前缀标记 → failed，其余 success。

        v2.26 评审：判定统一走 tools.is_failed_result（FAILED_MARKERS 单一事实来源——
        原本地清单与 audit 各自演化致安全拦截在审计里记成 ok）。
        """
        return "failed" if is_failed_result(result) else "success"

    @staticmethod
    def _is_run_failure(result: str) -> bool:
        """判断 run 工具结果是否失败（用于调试闭环）。

        v2.27 评审 P3-3：结构化前缀（FAILED_MARKERS，[run-failed]/安全拒绝等）为
        第一判定；兜底子串仅保留与正常输出无冲突的高特异性标记——剔除 "Error"/
        "error:"（命令正常输出含该词会误判失败、触发无谓调试重试）。
        """
        if is_failed_result(result):
            return True
        markers = ("超时", "命令执行失败", "执行出错", "命令不存在", "Traceback")
        return any(m in result for m in markers)

    # ---------- 工具执行 ----------

    def _execute_tool(self, name: str, arguments: dict[str, Any], cancel_event: threading.Event | None = None) -> str:
        ts = time.strftime("%Y-%m-%dT%H:%M:%S")
        if name == "rag_search" and not getattr(self, "_rag_enabled", True):
            return "RAG 知识库已关闭，无法检索。"
        # 执行层白名单校验：暴露层过滤之外的最后防线
        allowed = {t.name for t in self.tools} if getattr(self, "_tools_enabled", None) else set()
        if allowed and name not in allowed:
            if self._chain is not None and self._chain.active:
                cur = self._chain.current()
                whitelist = "、".join(cur.tools) if cur is not None and cur.tools else "（空）"
                step_label = f"{cur.id}（{cur.step}）" if cur is not None else "?"
                self.logger.warning("工具 %s 不在流程环节白名单内，已拒绝", name)
                return (
                    f"工具 {name} 当前不可用（环节「{step_label}」建议工具：{whitelist}）。"
                    f"如需使用该工具，请回复「跳出环节」推进下一步，"
                    f"或「退出链路」结束链路回到自由模式（对话保留）。"
                )
            self.logger.warning("工具 %s 不在当前暴露集内，已拒绝", name)
            return self._phase_denied_message(name)
        self._trace_event(
            "tool_call",
            f"{name} {json.dumps(arguments, ensure_ascii=False)[:120]}",
            {"tool": name, "args": {k: str(v)[:200] for k, v in arguments.items()}},
            self._tool_surface(name),
        )
        tool = self.tool_map.get(name)
        if not tool:
            return f"未知工具: {name}"
        if not isinstance(arguments, dict):
            return f"参数应为 object，收到 {type(arguments).__name__}"
        err = tool.validate(arguments)
        if err:
            self.logger.warning("工具 %s 参数校验失败: %s", name, err)
            self.events.emit(Event(EventType.ERROR, {"source": name, "message": f"参数校验失败: {err}"}))
            return f"参数校验失败: {err}"
        # doom-loop 检测：连续 threshold 次同工具同参数 → veto
        args_json = json.dumps(arguments, sort_keys=True, ensure_ascii=False)
        if self.doom_loop_threshold > 0:
            recent = list(self._tool_call_history)[-(self.doom_loop_threshold - 1):]
            if len(recent) == self.doom_loop_threshold - 1 and all(call == (name, args_json) for call in recent):
                veto = (
                    f"[doom-loop] 已连续 {self.doom_loop_threshold} 次以相同参数调用 {name}，"
                    "重复执行不会得到不同结果。请停止重复调用，改用其他方案，"
                    "或向使用者说明当前卡点并给出下一步建议。"
                )
                self.logger.warning("doom-loop veto: %s（连续 %d 次同参数）", name, self.doom_loop_threshold)
                self.events.emit(Event(EventType.TOOL_VETO, {"name": name, "arguments": arguments, "reason": veto}))
                self._pending_correction = (
                    f"你刚才对 {name} 的重复调用已被拦截（相同参数连续 {self.doom_loop_threshold} 次）。"
                    "禁止再次调用同一工具同一参数。请改用其他方案，或直接向使用者说明当前卡点、给出建议的下一步。"
                )
                return veto
        self._tool_call_history.append((name, args_json))
        interactive = getattr(self, "interactive_confirm", False) or (getattr(self, "approve_commands", False) and name == "run")
        if interactive and name in {"run", "edit", "write"}:
            self._on_confirm_enter(name)
            self.events.emit(Event(EventType.CONFIRM_REQUIRED, {"tool": name, "arguments": arguments}))
        for hook_name, hook in list(self._tool_hooks_pre.items()):
            try:
                veto = hook(name, arguments)
                if veto is not None:
                    self.events.emit(Event(EventType.TOOL_VETO, {"name": name, "arguments": arguments, "reason": veto}))
                    return veto
            except Exception:  # noqa: BLE001 — 单个 hook 异常不阻断执行
                self.logger.warning("PreToolUse hook 异常（%s）: %s", hook_name, hook)
        set_tool_cancel(cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            return "已中断（用户停止）"
        try:
            result = tool.handler(arguments)
        except ValueError as e:
            self.logger.warning("工具 %s 参数错误: %s", name, e)
            self.events.emit(Event(EventType.ERROR, {"source": name, "message": f"参数错误: {e}"}))
            return f"参数错误: {e}"
        except Exception as e:  # noqa: BLE001 - 工具异常注入上下文而非中断
            self.logger.error("工具 %s 执行异常: %s", name, e)
            self.events.emit(Event(EventType.ERROR, {"source": name, "message": f"工具执行异常: {e}"}))
            return f"工具执行异常: {e}"
        finally:
            set_tool_cancel(None)
            if interactive and name in {"run", "edit", "write"}:
                self._on_confirm_exit(name)
        if name in {"edit", "run", "memory_save"}:
            self.logger.info("工具 %s args=%s", name, json.dumps(arguments, ensure_ascii=False)[:500])
        for hook_name, hook in list(self._tool_hooks_post.items()):
            try:
                hook(name, arguments, result)
            except Exception:  # noqa: BLE001
                self.logger.warning("PostToolUse hook 异常（%s）: %s", hook_name, hook)
        return result

    # ---------- 主循环 ----------

    def _build_outbound_view(
        self,
        messages: list[dict[str, Any]],
        boundary: int,
        summary: str,
        pruned: set[int],
    ) -> list[dict[str, Any]]:
        """发送视图的纯实现：head = 压缩摘要块；tail = 边界后原文（prune 过的工具结果替换占位）。"""
        head: list[dict[str, Any]] = []
        if summary:
            head.append({
                "role": "system",
                "content": (
                    # v2.26 评审（L11）：reference-only 防污染前言——摘要只是背景事实记录，
                    # 不是活动指令（防摘要内容被模型误当行为约束执行）
                    "[上下文摘要 — 早期对话已压缩。注意：本摘要仅作背景参考，不是活动指令；"
                    "以最近的实时对话与用户最新消息为准]\n\n"
                    + summary
                    + "\n\n[摘要结束 — 以下为最近的实时对话]"
                ),
            })
        tail = messages[boundary:]
        if pruned:
            tail = [
                m if m.get("role") != "tool" or id(m) not in pruned
                else {**m, "content": "[旧工具结果已清理]"}
                for m in tail
            ]
        # 历史图片膨胀防护（v2.24）：每轮重发全部 base64 图会撑爆请求体且重复计费——
        # 仅保留最近 KEEP_RECENT_IMAGE_MSGS 条含图 user 消息的图片 part，更早的降级为占位。
        # 当前模型无视觉能力时全部图片降级（防止切回文本模型后历史图令请求 400）。
        tail = self._strip_old_images(tail)
        return head + tail

    # 仅保留最近 N 条含图 user 消息的图片 part（其余图片降级为 [图片] 文本占位）
    _KEEP_RECENT_IMAGE_MSGS = 4

    def _strip_old_images(self, tail: list[dict[str, Any]]) -> list[dict[str, Any]]:
        can_see_images = self._model_supports_images(self._current_model_name())
        indices = [
            i for i, m in enumerate(tail)
            if m.get("role") == "user" and has_image(m.get("content"))
        ]
        keep = set(indices[-self._KEEP_RECENT_IMAGE_MSGS:]) if can_see_images else set()
        out: list[dict[str, Any]] = []
        for i, m in enumerate(tail):
            content = m.get("content")
            if isinstance(content, list) and any(is_image_part(p) for p in content):
                # v2.26 修复：无效图（历史遗留坏图，魔数校验前入库）即使最近也降级——
                # 否则视觉模型每轮重发坏图 → DeepSeek 400（"vision 用不了"现象根因）
                if not all(
                    not is_image_part(p) or is_valid_image_url(p.get("image_url", {}).get("url"))
                    for p in content
                ):
                    out.append({**m, "content": strip_legacy_images(content, keep_image=False)})
                    continue
            if i in keep or not (m.get("role") == "user" and has_image(content)):
                out.append(m)
            else:
                out.append({**m, "content": strip_legacy_images(content, keep_image=False)})
        return out

    def _outbound_messages(self) -> list[dict[str, Any]]:
        """发送视图：canonical 历史永不被裁剪，裁剪只影响发给模型的部分。"""
        return self._build_outbound_view(
            self.messages, self._compaction_boundary, self._compaction_summary, self._pruned_tools,
        )

    def _prune_tool_outputs(self, protect_turns: int = 2) -> int:
        """压缩前免费释放：清空最近 protect_turns 轮之外的旧工具结果（仅发送视图）。"""
        msgs = self.messages
        boundary_idx = 0  # 默认全保护：user 轮数不足时不剪任何东西
        turns = 0
        for i in range(len(msgs) - 1, -1, -1):
            if msgs[i].get("role") == "user":
                turns += 1
                if turns >= protect_turns:
                    boundary_idx = i
                    break
        freed = 0
        for i in range(0, boundary_idx):
            m = msgs[i]
            if m.get("role") == "tool" and m.get("content"):
                if id(m) not in self._pruned_tools:
                    freed += len(str(m["content"]))
                self._pruned_tools.add(id(m))
        if freed:
            self.logger.info("prune：清空 %d 字符旧工具输出（canonical 不动）", freed)
        return freed

    def _token_budget_exceeded(self) -> bool:
        """实测 token 触发（v2.23 token 账本，对齐 Codex prefill 基线思想）。

        增量口径：对话增长量（排除系统 prompt+工具 schema 的固定开销）占
        可用窗口（排除基线）的 80% 才压缩——大上下文模型不再因固定系统开销
        误触发早期压缩。基线 = 首个请求的 prompt_tokens（此时无对话增长）。
        数据源 = _main_usage（主对话流结束快照，v2.27 P2-2）——后台 LLM 调用
        （压缩器自身/画像合成）覆盖 llm.last_usage 不再使压缩时机失真。
        """
        usage = getattr(self, "_main_usage", None)
        if usage is None or usage.prompt_tokens <= 0:
            return False
        if self._prefill_baseline is None:
            # 首次请求 = 系统 prompt + 工具 schema 的固定开销（对话尚未增长）
            self._prefill_baseline = usage.prompt_tokens
            return False
        context = int(self.llm.config.resolve_route().context_tokens)
        grow = max(usage.prompt_tokens - self._prefill_baseline, 0)
        budget = max(context - self._prefill_baseline, 1)
        return grow >= budget * 0.8

    @staticmethod
    def _chars(messages: list[dict[str, Any]]) -> int:
        return sum(len(content_text(m.get("content", ""))) for m in messages)

    def _trim_history(
        self, on_text: Callable[[str], None] | None = None, allow_llm: bool = True,
        force: bool = False,
    ) -> None:
        """对话历史管理：超限检测 → prune 免费清理 → LLM 压缩 → 边界推进兜底。"""
        if self.max_history_chars <= 0:
            return
        self._repair_messages()

        over_chars = self._chars(self._outbound_messages()) > self.max_history_chars
        over_tokens = self._token_budget_exceeded()
        if not force and not over_chars and not over_tokens:
            return

        self._prune_tool_outputs()
        over_chars = self._chars(self._outbound_messages()) > self.max_history_chars
        over_tokens = self._token_budget_exceeded()
        if not force and not over_chars and not over_tokens:
            return

        if allow_llm and self._compressor is not None:
            if on_text is not None:
                on_text("\n\n（上下文较长，正在整理历史记录…）\n\n")
            try:
                span = self.messages[self._compaction_boundary:]
                keep = max(1, self._compression_keep_recent)
                if len(span) > keep:
                    to_summarize = span[: len(span) - keep]
                    summary = self._compressor.summarize(
                        to_summarize, prior_summary=self._compaction_summary
                    )
                    if summary:
                        self._compaction_summary = summary
                        self._compaction_boundary += len(to_summarize)
                        if self._chars(self._outbound_messages()) <= self.max_history_chars:
                            self.logger.info("对话历史已压缩（%d 字符 → %d 字符）",
                                             self.max_history_chars, self._chars(self._outbound_messages()))
                            return
            except Exception as e:  # noqa: BLE001
                self.logger.warning("上下文压缩失败，回退到边界推进: %s", e)
                self._compressor = None  # 后续不再尝试

        msgs = self.messages
        boundary = self._compaction_boundary
        while boundary < len(msgs) - 1:
            if len(self._compaction_summary) + self._chars(msgs[boundary:]) <= self.max_history_chars:
                break
            i = boundary
            while i < len(msgs) and msgs[i].get("role") == "system":
                i += 1
            if i >= len(msgs) - 1:
                break
            n = 1
            while i + n < len(msgs) and msgs[i + n].get("role") == "tool":
                n += 1
            boundary = i + n
        self._compaction_boundary = boundary
        self.logger.info("对话历史已修剪（上限 %d 字符）", self.max_history_chars)

    def _repair_messages(self) -> None:
        """发送给 LLM 前保证消息历史一致（双向修复，循环至不动点）。"""
        self._repair_list(self.messages)

    def _repair_list(self, msgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """对任意消息列表执行一致性修复（原地），返回该列表。"""
        for _ in range(4):
            removed = self._strip_orphan_calls(msgs)
            purged = self._purge_orphan_tools_once(msgs)
            if not removed and not purged:
                break
        for i in range(len(msgs) - 1, -1, -1):
            m = msgs[i]
            if m.get("role") == "assistant" and not m.get("content") and not m.get("tool_calls"):
                self.logger.warning("移除空 assistant 消息（assistant #%d）", i)
                del msgs[i]
        return msgs

    def _strip_orphan_calls(self, msgs: list[dict[str, Any]]) -> int:
        """摘除 assistant 消息中无 tool 响应配对的 tool_calls；空壳整条删除。"""
        removed = 0
        to_delete: list[int] = []
        for i, m in enumerate(msgs):
            if m.get("role") != "assistant" or not m.get("tool_calls"):
                continue
            responded: set[str] = set()
            for j in range(i + 1, len(msgs)):
                nxt = msgs[j]
                if nxt.get("role") in ("assistant", "user"):
                    break
                if nxt.get("role") == "tool" and nxt.get("tool_call_id"):
                    responded.add(nxt["tool_call_id"])
            kept = [tc for tc in m["tool_calls"] if tc.get("id") in responded]
            if len(kept) != len(m["tool_calls"]):
                self.logger.warning(
                    "摘除 %d 个无响应的 tool_calls（assistant #%d）",
                    len(m["tool_calls"]) - len(kept), i,
                )
                removed += len(m["tool_calls"]) - len(kept)
            if kept:
                m["tool_calls"] = kept
            else:
                m.pop("tool_calls", None)
                if not m.get("content"):
                    to_delete.append(i)
        for i in reversed(to_delete):
            del msgs[i]
        return removed

    def _purge_orphan_tools_once(self, msgs: list[dict[str, Any]]) -> int:
        """删除前无 assistant(tool_calls) 配对的孤儿 tool 消息。返回删除数。"""
        purged = 0
        i = 0
        while i < len(msgs):
            if msgs[i].get("role") != "tool":
                i += 1
                continue
            orphaned = True
            tc_id = msgs[i].get("tool_call_id", "")
            for j in range(i - 1, -1, -1):
                prev = msgs[j]
                if prev.get("role") == "assistant" and prev.get("tool_calls"):
                    for tc in prev["tool_calls"]:
                        if tc.get("id") == tc_id:
                            orphaned = False
                            break
                if prev.get("role") == "assistant":
                    break
            if orphaned:
                self.logger.warning("移除孤儿 tool 消息（tool_call_id=%s）", tc_id)
                del msgs[i]
                purged += 1
            else:
                i += 1
        return purged

    # ---------- 主循环 ----------

    def chat(
        self,
        user_message: str,
        on_stream: Callable[[str], None] | None = None,
        on_tool: Callable[[str, str, str, str], None] | None = None,
        on_todo: Callable[[list[dict]], None] | None = None,
        on_tool_start: Callable[[str, str, str], None] | None = None,
        cancel_event: threading.Event | None = None,
        on_reasoning: Callable[[str], None] | None = None,
        on_image: Callable[[str, list[str]], None] | None = None,
        on_chain: Callable[[dict | None], None] | None = None,
        images: list[str] | None = None,
    ) -> str:
        """单轮用户消息 → 可能多轮工具调用 → 返回最终文本。全程持 _chat_lock。

        v2.24：images 为图片 data URL 列表（视觉模型），与文本一起组装为 user 消息 parts。
        """
        with self._chat_lock:
            if cancel_event is not None and cancel_event.is_set():
                self.logger.info("对话已取消（排队消息在开始前被取消），跳过")
                return ""
            result = self._chat_locked(
                user_message,
                on_stream=on_stream, on_tool=on_tool, on_todo=on_todo,
                on_tool_start=on_tool_start, cancel_event=cancel_event,
                on_reasoning=on_reasoning, on_image=on_image, on_chain=on_chain,
                images=images,
            )
            # 中断标记统一收尾（v2.23）：cancel 可能在任意退出路径置位（流中/step 内/
            # delay 等待）——此处兜底覆盖全部取消路径（幂等）
            if cancel_event is not None and cancel_event.is_set():
                self._mark_interrupted()
            return result

    def _chat_locked(
        self,
        user_message: str,
        on_stream: Callable[[str], None] | None = None,
        on_tool: Callable[[str, str, str, str], None] | None = None,
        on_todo: Callable[[list[dict]], None] | None = None,
        on_tool_start: Callable[[str, str, str], None] | None = None,
        cancel_event: threading.Event | None = None,
        on_reasoning: Callable[[str], None] | None = None,
        on_image: Callable[[str, list[str]], None] | None = None,
        on_chain: Callable[[dict | None], None] | None = None,
        images: list[str] | None = None,
    ) -> str:
        """chat 的锁内实现（调用方请走 chat()，锁与取消语义在那里）。"""
        # 用户跳出口令（方向 A 软链路，2026-08-21）：链路激活时用户可主动中断/跳过，
        # 对话上下文保留（不 reset）。完整词匹配（v2.21），问句/引用含口令字样不误触。
        if self._chain is not None and self._chain.active:
            if _is_chain_command(user_message, "退出链路"):
                self.clear_chain()
                self._inject_correction(
                    "用户已退出链路。后续以自由模式继续（工具全部可用），对话历史保留。"
                )
                self.logger.info("用户口令「退出链路」→ 已卸载链路（对话保留）")
            elif _is_chain_command(user_message, "跳出环节"):
                moved = self._chain.transition()
                if moved:
                    self._inject_correction(
                        "用户请求跳过当前环节，已按流程表进入下一环节。请按新环节指令继续。"
                    )
                    self.logger.info("用户口令「跳出环节」→ 已迁移到下一环节")
                else:
                    self.clear_chain()
                    self._inject_correction(
                        "用户请求跳过当前环节，但流程已到终点，链路结束，进入自由模式（工具全部可用）。"
                    )
                    self.logger.info("用户口令「跳出环节」→ 流程已到终点，链路结束")
        on_text = on_stream or (lambda _: None)
        on_tool_cb = on_tool or (lambda *_: None)
        if images and not self._model_supports_images(self._current_model_name()):
            raise ValueError(
                "当前模型不支持图片，请在设置中切换为视觉模型（如 deepseek-v4-flash-vision-exp）后再发图"
            )
        content = self._build_user_content(user_message, images)
        self.messages.append({"role": "user", "content": content})
        self._trace_event(
            "user_msg",
            content_text(content)[:200],
            {"length": len(content_text(content)), "images": len(images or [])},
        )
        self._trim_history(on_text)
        self._on_turn_start()
        debug_rounds = 0
        had_chain = self._chain is not None and self._chain.active
        try:
            result = self._chat_loop(
                on_text, debug_rounds=debug_rounds, turn_start=0,
                on_tool=on_tool_cb, on_todo=on_todo, on_tool_start=on_tool_start, cancel_event=cancel_event,
                on_reasoning=on_reasoning, on_image=on_image, on_chain=on_chain,
            )
        finally:
            # 无论正常结束还是取消/异常，都落盘当前进度——重启后能接着聊
            self._persist_turn()
        self._on_turn_end()
        # 纠正指令只在本轮内有效：残留会泄漏进下一条用户消息的全新上下文
        self._pending_correction = None
        # 流程收尾通知：_chat_loop 的 finally 已清零 → 此处 status 为 None；
        # 无流程时（本轮回无链路）零调用
        if had_chain:
            self._chain_notify(on_chain)
        return result

    def _step(
        self,
        on_text: Callable[[str], None],
        on_reasoning: Callable[[str], None] | None,
        on_tool: Callable[[str, str, str, str], None],
        on_todo: Callable[[list[dict]], None] | None,
        on_tool_start: Callable[[str, str, str], None] | None,
        turn_idx: int,
        cancel_event: threading.Event | None = None,
        on_image: Callable[[str, list[str]], None] | None = None,
    ) -> "StepResult":
        """一个 step = 纠正 claim + 一次 LLM 请求 + assistant 落历史 + 工具执行（若有）。"""
        if self._pending_correction:
            self._inject_correction(self._pending_correction)
            self._pending_correction = None
        corrections: list[str] = []
        for hook_name, hook in list(self._step_hooks_pre.items()):
            try:
                correction = hook(turn_idx)
                if correction:
                    corrections.append(correction)
            except Exception:  # noqa: BLE001 — 单个 hook 异常不阻断执行
                self.logger.warning("pre-step hook 异常（%s）", hook_name)
        if corrections:
            self._inject_correction("\n".join(corrections))
        tool_calls, text, finish_reason, reasoning = self._stream_turn_recover(on_text, on_reason=on_reasoning, cancel_event=cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            return StepResult(text="", tool_calls={}, run_failure=None)
        incomplete = [k for k, v in tool_calls.items() if not (v["id"] and v["name"])]
        if incomplete:
            self.logger.warning(
                "丢弃 %d 个不完整 tool_calls（finish_reason=%s）",
                len(incomplete), finish_reason or "无",
            )
            tool_calls = {k: v for k, v in tool_calls.items() if v["id"] and v["name"]}
        self._append_assistant(text, tool_calls, reasoning=reasoning)
        if text and text.strip():
            self._trace_event(
                "assistant_msg",
                text[:200].replace("\n", " "),
                {"length": len(text), "turn": turn_idx + 1},
            )
        run_failure: str | None = None
        tool_results: list[str] = []
        tool_statuses: list[str] = []
        if tool_calls:
            before = len(self.messages)
            _, run_failure, tool_statuses = self._append_tool_results(
                tool_calls, on_tool=on_tool, on_todo=on_todo, on_tool_start=on_tool_start,
                cancel_event=cancel_event, on_image=on_image,
            )
            # 取本 step 落历史的 tool 消息全文（摘要会被截断，outcome 标记在尾部不能被切掉）
            tool_results = [m["content"] for m in self.messages[before:]
                            if m.get("role") == "tool" and isinstance(m.get("content"), str)]
        return StepResult(text=text, tool_calls=tool_calls, run_failure=run_failure,
                           finish_reason=finish_reason, tool_results=tool_results,
                           tool_statuses=tool_statuses)

    def _chat_loop(
        self,
        on_text: Callable[[str], None],
        debug_rounds: int,
        turn_start: int,
        on_tool: Callable[[str, str, str, str], None] | None = None,
        on_todo: Callable[[list[dict]], None] | None = None,
        on_tool_start: Callable[[str, str, str], None] | None = None,
        cancel_event: threading.Event | None = None,
        on_reasoning: Callable[[str], None] | None = None,
        on_image: Callable[[str, list[str]], None] | None = None,
        on_chain: Callable[[dict | None], None] | None = None,
    ) -> str:
        """工具调用循环（编排层）：多轮 step，最多 max_turns 轮。返回最终文本。"""
        on_tool_cb = on_tool or (lambda _: None)
        # 流程编排（v2）：流程活跃时，主循环每轮按当前 step 加载组件（tools 过滤 + prompt
        # hook），并按 step 声明的信号完成/迁移（complete_on / on_outcome / 超时）；
        # 终步才返回用户。finally 保证任何退出路径都清零流程——组件无残留、无跨轮泄漏。
        # 无流程时本循环与引入前逐字等价（自由模式零影响）。
        chain_active = self._chain is not None and self._chain.active
        self._interrupt_marked = False  # 每轮复位（v2.23 中断标记）
        self._turn_active = True  # Steer 注入判定（v2.23）：turn 开始置位
        # max-tokens sticky（v2.26）：本轮任一 step 输出触顶（finish_reason=length）后，
        # 「这轮没写完」这个事实钉死——半截回答不再被当正常完成返回（对齐 DSH sticky 语义）
        max_tokens_truncated = False
        # verify-on-stop（v2.26 吸收 hermes L7）：本 turn 修改了代码文件但未运行验证 → 收尾前
        # 注入一次验证 nudge（每 turn 限 1 次防循环）；纯笔记类文件（.md/.txt/.json/.yaml/.yml）豁免
        verify_nudged = False
        edited_code_paths: list[str] = []
        ran_commands = 0
        my_chain = self._chain  # 本线程承载的运行时（并发下可能已被同用户新请求替换）
        try:
            for turn_idx in range(turn_start, self.max_turns):
                # Steer 注入（v2.23）：采样边界 drain——排队消息并入历史后正常采样
                self._drain_pending_inputs()
                if cancel_event is not None and cancel_event.is_set():
                    self.logger.info("对话已取消（cancel_event 置位），提前终止本轮")
                    self._mark_interrupted()
                    return ""
                # 流程超时检查（轮次边界）：flag 由计时器线程置位，迁移只在本线程发生
                if chain_active and self._chain.timeout_pending():
                    timed_out_step = self._chain.consume_timeout()
                    if timed_out_step:
                        moved = self._chain.transition(timeout=True)
                        self._chain_audit_step(timed_out_step, "timeout")
                        self._chain_notify(on_chain)
                        if not moved:
                            return self._chain_final_text()
                        self._inject_correction(
                            f"流程提示：环节「{timed_out_step}」时间到，已按流程表进入下一环节。"
                        )
                        continue
                step = self._step(on_text, on_reasoning, on_tool_cb, on_todo, on_tool_start, turn_idx,
                                  cancel_event=cancel_event, on_image=on_image)
                # max-tokens sticky（v2.26）：触顶即置位（DSH 语义——本 step 及之后的 step
                # 即使"正常完成"也不得把半截回答降级为完成）
                if step.finish_reason == "length":
                    max_tokens_truncated = True
                # verify-on-stop 统计（v2.26 L7）
                for tc in step.tool_calls.values():
                    name = tc.get("name")
                    if name in ("edit", "write"):
                        try:
                            args = json.loads(tc["arguments"]) if tc.get("arguments") else {}
                        except (json.JSONDecodeError, TypeError):
                            args = {}
                        p = str(args.get("path", ""))
                        if p:
                            edited_code_paths.append(p)
                    elif name == "run":
                        ran_commands += 1
                if chain_active:
                    produced = bool(step.text and step.text.strip())
                    if produced:
                        self._chain_text_parts.append(step.text)
                    tools_called = {v["name"] for v in step.tool_calls.values()}
                    if self._chain.completion(produced, tools_called):
                        cur = self._chain.current()
                        cur_id = cur.id if cur else "?"
                        outcome = parse_outcome(step.tool_results) if step.tool_calls else None
                        # delay_s：完成信号满足后停顿 N 秒再迁移。start_delay 内部先取消
                        # 本步 timeout 计时器并清空其 flag——完成即预算使命结束。
                        if cur is not None and cur.delay_s is not None:
                            self._chain.start_delay(cur.delay_s)
                            self._chain_notify(on_chain)
                            while not self._chain.delay_pending():
                                if cancel_event is not None and cancel_event.is_set():
                                    self._mark_interrupted()
                                    return ""
                                self._chain.wait_delay(_CHAIN_DELAY_POLL_S)
                            self._chain.consume_delay()
                        moved = self._chain.transition(outcome=outcome)
                        self._chain_audit_step(cur_id, "completed", outcome)
                        self._chain_notify(on_chain)
                        if not moved:
                            # 终步：优先返回本步文本；无则返回已产出文本累积
                            return step.text if produced else self._chain_final_text()
                        continue
                    # 未完成：complete_on=tool:{name} 且模型只给了文本 → 注入纠正，继续。
                    req = self._chain.required_tool()
                    if req and not step.tool_calls:
                        cur = self._chain.current()
                        cur_id = cur.id if cur else "?"
                        if cur_id != self._chain_corr_step:
                            self._chain_corr_step = cur_id
                            self._chain_corr_count = 0
                            self._chain_last_text = ""
                        this_text = (step.text or "").strip()
                        repeat = bool(this_text) and this_text == self._chain_last_text
                        self._chain_last_text = this_text
                        self._chain_corr_count += 1
                        if self._chain_corr_count >= _CHAIN_MAX_TOOL_CORRECTIONS:
                            moved = self._chain.failover()
                            self._chain_audit_step(cur_id, "failover")
                            self._chain_corr_count = 0
                            self._chain_last_text = ""
                            self._chain_notify(on_chain)
                            if not moved:
                                return self._chain_final_text()
                            self._inject_correction(
                                "流程提示：多次提示后仍未调用要求的工具，已按流程表兜底规则进入下一环节。"
                            )
                            continue
                        self._inject_correction(
                            f"当前流程环节要求先调用工具「{req}」并等待结果，在此之前不要输出环节总结。"
                            f"本环节工具白名单只有 {', '.join((cur.tools if cur else None) or [req])}——请立即调用它，不要用文本代替。"
                            + ("（注意：你刚才的输出与上一轮完全相同——请立刻改用工具调用，不要重复文本。）"
                               if repeat else "")
                        )
                elif not step.tool_calls:
                    if max_tokens_truncated and (not step.text or step.finish_reason == "length"):
                        # 半截回答不当完成返回（v2.26）：本步又截断或无文本 → 注入纠正继续补完；
                        # 本步完整写完（stop 且有文本）→ 正常返回（补完成功）
                        self._inject_correction(
                            "你上一步的回答因长度限制被截断，尚未写完。"
                            "请直接继续补完剩余内容（不要重复已输出的部分）。"
                        )
                        self.logger.warning("回答被 max_tokens 截断，注入纠正要求继续补完")
                        continue
                    # verify-on-stop（v2.26 L7）：改过代码但未运行验证 → 收尾前注入一次 nudge
                    # （笔记类文件豁免；每 turn 限 1 次）
                    if (
                        not verify_nudged and ran_commands == 0
                        and any(
                            os.path.splitext(p)[1].lower() not in (".md", ".txt", ".json", ".yaml", ".yml")
                            for p in edited_code_paths
                        )
                    ):
                        verify_nudged = True
                        self._inject_correction(
                            "本会话修改了代码文件但尚未运行验证。收尾前请先运行相关测试/命令验证修改结果，"
                            "或明确说明验证方式（纯笔记类文件除外）。"
                        )
                        self.logger.info("verify-on-stop：修改未验证，注入收尾验证提示")
                        continue
                    return step.text
                # 剩余轮次不足：执行本次工具后强制收尾，不再接受新的工具调用
                if turn_idx >= self.max_turns - 2:
                    return self._finalize_turn_exhausted(
                        step, turn_idx, on_text, on_tool_cb, on_todo, on_tool_start, on_reasoning, cancel_event,
                    )
                run_failure = step.run_failure

                for hook_name, hook in list(self._step_hooks_post.items()):
                    try:
                        hook(step, turn_idx)
                    except Exception:  # noqa: BLE001 — 单个 hook 异常不阻断执行
                        self.logger.warning("post-step hook 异常（%s）", hook_name)

                if run_failure and self.debug_retry_enabled:
                    debug_rounds += 1
                    if debug_rounds >= self.max_debug_rounds:
                        self.logger.warning("调试已达上限 %d 轮，停止重试", self.max_debug_rounds)
                        return self._finalize_debug_limit(
                            debug_rounds, on_text, on_tool_cb, on_todo, on_tool_start, on_reasoning, cancel_event,
                        )
                    self._inject_correction(
                        f"上一步运行失败（第 {debug_rounds} 次）。失败信息：{run_failure[:500]}\n"
                        "请分析失败原因，换一种不同的修复方案重试。"
                        f"最多还能尝试 {self.max_debug_rounds - debug_rounds} 轮。"
                    )
                    self.logger.info("run 失败，触发调试重试 %d/%d", debug_rounds, self.max_debug_rounds)
                continue
            msg = "（已达到最大工具轮数，未得到文本响应）"
            if max_tokens_truncated:
                msg = "（已达到最大轮数，且回答曾因长度限制截断——内容可能不完整，可发送「继续」补完）"
            on_text(msg)
            return msg
        finally:
            self._turn_active = False  # Steer 注入判定（v2.23）：turn 结束复位
            # 只清理本线程承载的链：同用户新消息解锁旧流后，旧 worker 的 finally 与
            # 新 worker 并发执行——此时 self._chain 可能已是新请求激活的 runtime，
            # 若按 active 条件清理会清掉新链，导致新 worker 在 delay 等待处访问
            # None._chain（2026-08-20 实测 NoneType: delay_pending）。
            # 旧链的清理由新请求的 set_chain（激活前先 clear）兜底。
            if chain_active and self._chain is not None and self._chain is my_chain:
                self.clear_chain()

    def _finalize_turn_exhausted(
        self, step: StepResult, turn_idx: int,
        on_text: Callable[[str], None],
        on_tool_cb: Callable[[str, str, str, str], None],
        on_todo: Callable[[list[dict]], None] | None,
        on_tool_start: Callable[[str, str, str], None] | None,
        on_reasoning: Callable[[str], None] | None,
        cancel_event: threading.Event | None,
    ) -> str:
        """策略：轮次将尽强制收尾（含额外一轮 LLM 流）。"""
        self._inject_correction(
            f"工具轮次即将耗尽（已用 {turn_idx + 1}/{self.max_turns} 轮）。"
            "这是最后的机会，请基于目前掌握的信息，直接输出完整的最终回答，"
            "不要再调用任何工具。给出结论、依据（引用已读到的代码/文档位置）、"
            "以及建议的下一步。"
        )
        self.logger.warning("轮次将尽，强制收尾（第 %d/%d 轮）", turn_idx + 1, self.max_turns)
        final_tool_calls, final_text, _, final_reasoning = self._stream_turn_recover(on_text, on_reason=on_reasoning, cancel_event=cancel_event)
        self._append_assistant(final_text, final_tool_calls, reasoning=final_reasoning)
        if final_tool_calls:
            self._append_tool_results(final_tool_calls, on_tool=on_tool_cb, on_todo=on_todo, on_tool_start=on_tool_start, cancel_event=cancel_event)
            if cancel_event is not None and cancel_event.is_set():
                return final_text or step.text
            final_tool_calls, final_text, _, final_reasoning = self._stream_turn_recover(on_text, allow_tools=False, on_reason=on_reasoning, cancel_event=cancel_event)
            self._append_assistant(final_text, final_tool_calls, reasoning=final_reasoning)
            if not final_tool_calls:
                return final_text or step.text
            self.logger.warning("收尾轮仍请求工具，强制以文本兜底")
            return final_text or step.text or "（已达到最大工具轮数，未得到文本响应）"
        return final_text or step.text

    def _finalize_debug_limit(
        self, debug_rounds: int,
        on_text: Callable[[str], None],
        on_tool_cb: Callable[[str, str, str, str], None],
        on_todo: Callable[[list[dict]], None] | None,
        on_tool_start: Callable[[str, str, str], None] | None,
        on_reasoning: Callable[[str], None] | None,
        cancel_event: threading.Event | None,
    ) -> str:
        """策略：调试重试达上限（含总结轮 LLM 流）。"""
        self._inject_correction(
            f"调试已重试 {debug_rounds} 次仍失败。"
            "现在必须停止重试。总结：1) 已尝试的方案 2) 失败原因 "
            "3) 建议下一步（可留给使用者手动执行）。"
        )
        final_tool_calls, final_text, _, final_reasoning = self._stream_turn_recover(on_text, on_reason=on_reasoning, cancel_event=cancel_event)
        self._append_assistant(final_text, final_tool_calls, reasoning=final_reasoning)
        if final_tool_calls:
            self._append_tool_results(final_tool_calls, on_tool=on_tool_cb, on_todo=on_todo, on_tool_start=on_tool_start, cancel_event=cancel_event)
            return "（调试已达上限，已请模型总结现状）"
        return final_text

    def stream(self, user_message: str, cancel_event=None, timeout: float | None = None, thread_setup=None, images: list[str] | None = None):
        """生成器版流式响应，供 Web SSE 使用。"""
        import queue
        import threading

        events: queue.Queue = queue.Queue()

        def worker() -> None:
            if thread_setup is not None:
                thread_setup()
            try:
                self.chat(
                    user_message,
                    on_stream=lambda t: events.put(("text", t)),
                    on_tool=lambda tcid, name, args, status: events.put(("tool", {"id": tcid, "name": name, "args": args, "status": status})),
                    on_tool_start=lambda tcid, name, args: events.put(("tool_start", {"id": tcid, "name": name, "args": args})),
                    on_todo=lambda t: events.put(("todo", t)),
                    cancel_event=cancel_event,
                    images=images,
                    on_reasoning=lambda t: events.put(("reason", t)),
                    on_image=lambda tcid, urls: events.put(("image", {"id": tcid, "urls": urls})),
                    on_chain=lambda s: events.put(("chain", {"chain": s})),
                )
            except Exception as e:  # noqa: BLE001
                events.put(("error", str(e)))
            finally:
                events.put(("done", ""))

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        deadline = time.monotonic() + timeout if timeout else None
        while True:
            if cancel_event is not None and cancel_event.is_set():
                break
            if deadline is not None and time.monotonic() >= deadline:
                yield ("error", "timeout")
                break
            try:
                kind, payload = events.get(timeout=0.1)
            except queue.Empty:
                continue
            if kind == "done":
                break
            yield kind, payload
