"""Agent 主循环 — 对话 + Function Calling 工具执行 + 流式输出。

流程:
  用户消息 → 组装 messages → LLM 流式响应
    ├─ 若含 tool_calls → 执行工具 → 以 role="tool" 追加 → 继续调用 LLM
    └─ 若为纯文本 → 交给调用方展示（CLI/Web 各自处理流式渲染）

P0/P1 增强:
  - 全部可调参数收敛到 YAML 配置（luna_agent/config.yaml）
  - 快照回滚：edit 工具修改前自动备份，/snapshot /rollback 一键回滚
  - 长记忆：memory_search/memory_save 沉淀高频报错、新手坑、案例
  - 操作日志：所有工具调用与修改落地 luna_agent/logs/luna_agent.log

P2 增强（对齐双角色架构）:
  - 规划/执行双阶段：plan 阶段只读（read/grep/list/memory_search），
    execute 阶段开放全部工具；阶段决定暴露的工具集与 system prompt 追加段
  - 调试闭环重试：run 失败自动回注 → 模型换方案重试 → 最多 max_debug_rounds 轮
"""

import json
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from .chain import Chain, ChainRuntime, parse_outcome
from .config import load_config
from .context import agent_root, build_system_prompt, find_project_root
from .events import Event, EventBus, EventType
from .llm import LLMClient
from .logging_setup import setup_logger
from .memory import MemoryStore
from .memory_v2 import LearnerProfile, TraceEvent, TraceWriter
from .learner_store import LearnerStore, migrate_legacy_memory, safe_name
from .persona import ManifestError, PersonaManifest, format_persona_block, list_personas, parse_persona
from .rag import KnowledgeBase
from .safety import SafetyPolicy
from .snapshot import SnapshotManager
from .state import AgentState, TaskStateMachine
from .tools import TodoList, Tool, make_tools, set_tool_cancel, tool_cancelled
from .compressor import ContextCompressor
from .audit import AuditLogger
from .meter import Meter
from .session import create_session_manager, migrate_legacy_sessions

# 规划阶段只暴露只读工具（Tool.readonly）；写工具（run/edit/write/memory_save）仅执行阶段可用

# tool:{name} 步纠错循环上限（2026-08-18 监控修复）：连续纯文本/重复输出达到上限即走
# on_fail 兜底迁移，不把 step 超时整段烧在无效纠正上（实测模型连发 10+ 轮重复文本直至 90s 超时）
_CHAIN_MAX_TOOL_CORRECTIONS = 3

# 链路停顿（delay_s）等待粒度：轮次内阻塞等 delay flag（零轮询 event.wait(timeout)，
# 超时粒度兼顾 cancel_event 响应延迟），SSE 通道不断开，前端靠 chain 事件的 delay_until 显示倒计时
_CHAIN_DELAY_POLL_S = 0.5

# 导师 id → 记忆库命名空间：人格档案按 prompts/personas/ 发现，记忆命名空间与其一一对应


@dataclass
class _StepResult:
    """单个 step（1 次 LLM 请求 + 其工具执行）的结果。"""

    text: str
    tool_calls: dict[int, dict[str, Any]]
    run_failure: str | None
    finish_reason: str = ""
    tool_results: list[str] = None  # type: ignore[assignment]  # 本 step 工具结果文本（链路 outcome 解析用）

    def __post_init__(self):
        if self.tool_results is None:
            self.tool_results = []


# 内置 hook 保留键：框架拥有（reflect/rollback 由 config 开关控制，audit 是合规路径），
# 外部 add_*_hook 覆盖或 remove_*_hook 移除这些键会与 config.yaml 双通道漂移——直接拒绝。
_PROTECTED_HOOK_NAMES = frozenset({"reflect", "rollback", "audit"})


class TeachingAgent:
    def __init__(
        self,
        llm: LLMClient | None = None,
        project_root: str | None = None,
        config_path: str | None = None,
        interactive_confirm: bool | None = None,
        confirm_callback: Callable[[str, dict[str, Any]], bool] | None = None,
        ask_callback: Callable[[str, list[str], bool, bool], dict] | None = None,
        phase: str = "plan",
        style: str = "luna",
        tools_enabled: bool = True,
        rag_enabled: bool = True,
        fresh: bool = False,
        user_id: str = "default",
    ):
        self.project_root = project_root or find_project_root()
        self.agent_root = agent_root()
        self.config = load_config(config_path)
        self._config_path = config_path
        self.llm = llm or LLMClient()

        self.user_id = user_id
        self.events = EventBus()

        # 工具级 hook（热插拔）：命名注册表 dict[name, fn]，保持插入顺序（3.7+）。
        # pre 返回非空文本 = veto（工具不执行）；post 观察/记录。
        # 分层边界：安全关键机制（doom-loop / 路径拦截）内联不可拔（见 _execute_tool）；
        # 策略机制（veto 扩展 / 观察记录）走 hooks。内置名 reflect/rollback/audit 受保护。
        self._tool_hooks_pre: dict[str, Callable[[str, dict[str, Any]], str | None]] = {}
        self._tool_hooks_post: dict[str, Callable[[str, dict[str, Any], str], None]] = {}

        cfg = self.config
        self.max_turns = int(cfg.get("agent").get("max_turns", 6))
        self.max_debug_rounds = int(cfg.get("agent").get("max_debug_rounds", 3))
        # 调试重试开关（2026-08-15）：关闭后 run 失败不再注入纠正重试——策略控制走配置，
        # 不热插拔（一行为一控制通道，ADR #18）
        self.debug_retry_enabled = bool(cfg.get("agent").get("debug_retry", True))
        self.doom_loop_threshold = int(cfg.get("agent").get("doom_loop_threshold", 3))
        # doom-loop 检测（对齐 OpenCode）：最近工具调用历史，连续 threshold 次同工具同参数 → veto
        self._tool_call_history: deque[tuple[str, str]] = deque(maxlen=10)
        # veto 前置纠正：doom-loop 拦截后，下一次 LLM 请求前注入的 system 纠正指令
        # （对齐 dsh 的 pre-step 拦截思想：纠正前置到请求前，而非只留在工具结果里）
        self._pending_correction: str | None = None
        # 输入排队（P1，对齐 dsh inbox）：chat() 全程持锁——并发/排队请求串行化，
        # 消息顺序 = 到达顺序；取消的排队消息在拿锁后直接跳过
        self._chat_lock = threading.Lock()
        # 主循环 hook（P2，对齐 dsh「新行为挂扩展点、不改循环」）+ 热插拔（命名注册表）：
        # pre = 请求前（返回纠正文本则注入）；post = step 完成后（观察/补记/纠正）。
        # reflect / 自动回滚已迁入 post hooks；调试重试留在循环（per-chat 计数器 + 收尾控制流）。
        self._step_hooks_pre: dict[str, Callable[[int], str | None]] = {}
        self._step_hooks_post: dict[str, Callable[[_StepResult, int], None]] = {
            "reflect": self._reflect_hook,
            "rollback": self._rollback_hook,
        }
        # 上下文压缩上限：0/未配置时按模型上下文窗口自动推导（1 token ≈ 1.2 字符，
        # 再留 20% 余量给输出与 system prompt）。1M 上下文的模型不应在 1.6 万字符就压缩。
        configured_chars = int(cfg.get("agent").get("max_history_chars", 0) or 0)
        if configured_chars > 0:
            self.max_history_chars = configured_chars
        else:
            ctx_tokens = cfg.get("llm").get("context_tokens") or self.llm.config.resolve_route().context_tokens
            self.max_history_chars = int(int(ctx_tokens) * 1.2 * 0.8)
        self.interactive_confirm = (
            interactive_confirm
            if interactive_confirm is not None
            else bool(cfg.get("permissions").get("interactive_confirm", False))
        )
        self._confirm_callback = confirm_callback or self._default_confirm
        self._ask_callback = ask_callback or self._default_ask
        self.todo_list = TodoList()

        # 上下文压缩（v2.3）：LLM 生成结构化摘要替代简单截断
        compression_cfg = cfg.get("context").get("compression").to_dict()
        self.compression_enabled = bool(compression_cfg.get("enabled", True))
        self._compression_keep_recent = int(compression_cfg.get("keep_recent", 6))
        self._compressor = ContextCompressor(self.llm) if self.compression_enabled else None

        # 流量计量（v2.7）：LLM 用量落 SQLite（llm_usage 表），为商业计费/用量分析打底；
        # 计量失败静默跳过，不阻断教学对话
        meter_cfg = cfg.get("meter").to_dict()
        self._meter = Meter(
            os.path.join(self.agent_root, meter_cfg.get("db", "meter.db")),
            enabled=bool(meter_cfg.get("enabled", True)),
        )
        self.llm.usage_callback = lambda rec: self._meter.record(rec, user_id=self.user_id)

        # 审计日志（v2.8）：安全轨迹落 SQLite（audit_log 表，与用量同库）——
        # post hook 记工具结果，EventBus 订阅记阶段/风格/审批/veto/错误
        audit_cfg = cfg.get("audit").to_dict()
        self._audit = AuditLogger(
            os.path.join(self.agent_root, audit_cfg.get("db", "meter.db")),
            enabled=bool(audit_cfg.get("enabled", True)),
            keep_days=int(audit_cfg.get("keep_days", 30)),
            user_id=self.user_id,
        )
        self._tool_hooks_post["audit"] = self._audit.post_tool_hook  # 框架直挂（保留键，外部不可热插拔）
        self._audit.subscribe(self.events)

        # 会话持久化（v2.4）：保存/恢复完整教学对话；后端可切换（file 默认 / sqlite 多实例）
        session_cfg = cfg.get("session").to_dict()
        self._session_mgr = create_session_manager(
            self.agent_root,
            backend=str(session_cfg.get("backend", "file")),
            max_per_style=int(session_cfg.get("max_per_style", 20)),
            user_id=self.user_id,
        )
        # 旧单用户会话布局 → sessions/<style>/default/（幂等、线程安全，v2.14）
        migrate_legacy_sessions(self.agent_root)

        # 快照 / 记忆 / RAG / 日志 —— 运行时数据固定落在智能体包根，随包移动
        snap_cfg = cfg.get("snapshot").to_dict()
        mem_cfg = cfg.get("memory").to_dict()
        rag_cfg = cfg.get("rag").to_dict()
        log_cfg = cfg.get("logging").to_dict()
        self.snapshot = SnapshotManager(
            self.agent_root,
            snapshot_dir=snap_cfg.get("dir", "snapshots"),
            max_keep=int(snap_cfg.get("max_keep", 50)),
            watch_root=self.project_root,
        )
        self.style = "luna"
        # 人格注册表：以 prompts/personas/ 目录扫描为单一真相，styles.md 仅作回退
        self._persona_registry, persona_errors = list_personas(os.path.join(self.agent_root, "prompts"))
        self.valid_styles = set(self._persona_registry) or {"luna"}
        if style in self.valid_styles:
            self.style = style
        elif self.style not in self.valid_styles:
            # 注册表非空但官方 luna 被移除时回退首个可用导师（避免 style ∉ valid_styles 死锁）
            self.style = sorted(self.valid_styles)[0]
        self.memory = MemoryStore(
            self.agent_root,
            memory_dir=mem_cfg.get("dir", "memory"),
            max_hits=int(mem_cfg.get("max_hits", 3)),
            namespace=self.style,
            user_id=self.user_id,
        )
        # 双层存储（ADR #19）：用户层学情（画像/错题/学习路径/追踪）跨导师共享；
        # 导师层个性化记忆由 MemoryStore 按 style×user 隔离。
        migrate_legacy_memory(self.agent_root)
        self.learner = LearnerStore(self.agent_root, user_id=self.user_id)
        # 与 LearnerStore 同口径（safe_name 小写化）：大小写用户名在 Linux 下不得分裂成两个目录
        user_learner_dir = os.path.join(self.agent_root, "memory", "learner", safe_name(self.user_id))
        self.tracer = TraceWriter(user_learner_dir, user_id=self.user_id)
        self.profile = LearnerProfile(user_learner_dir, user_id=self.user_id)
        self.logger = setup_logger(
            self.agent_root,
            log_dir=log_cfg.get("dir", "logs"),
            log_file=log_cfg.get("file", "luna_agent.log"),
            level=log_cfg.get("level", "INFO"),
            enabled=bool(log_cfg.get("enabled", True)),
        )
        for err in persona_errors:
            self.logger.warning("Persona manifest 问题: %s", err)

        # RAG 知识库（懒加载：模型在首次检索时才加载）
        # 仅当 RAG 目录存在且含文档时才构建，否则置空——避免无文档项目触发模型加载（联网探测卡顿）
        rag_dir_path = os.path.join(self.agent_root, rag_cfg.get("dir", "RAG"))
        has_rag_docs = os.path.isdir(rag_dir_path) and any(
            fname.endswith((".md", ".txt")) for fname in os.listdir(rag_dir_path)
        )
        self.rag = None
        if bool(rag_cfg.get("enabled", True)) and has_rag_docs:
            self.rag = KnowledgeBase(
                self.agent_root,
                rag_dir=rag_cfg.get("dir", "RAG"),
                model_name=rag_cfg.get("model", "BAAI/bge-small-zh-v1.5"),
                top_k=int(rag_cfg.get("top_k", 4)),
                chunk_max=int(rag_cfg.get("chunk_max", 1200)),
                chunk_overlap=int(rag_cfg.get("chunk_overlap", 100)),
            )

        # 执行反思（v3）：execute 阶段工具调用后自检，动态调整教学策略
        reflect_cfg = cfg.get("reflect").to_dict()
        self.reflect_enabled = bool(reflect_cfg.get("enabled", True))
        self.reflect_frequency = reflect_cfg.get("frequency", "milestone")

        # 权限策略与工具
        perm = cfg.get("permissions").to_dict()
        self.approve_commands = bool(perm.get("approve_commands", False))
        self.policy = SafetyPolicy.from_config(cfg)
        self._all_tools = make_tools(
            self.project_root,
            interactive_confirm=self.interactive_confirm,
            confirm=self._confirm_callback if (self.interactive_confirm or self.approve_commands) else None,
            snapshot_manager=self.snapshot if snap_cfg.get("enabled", True) else None,
            memory_store=self.memory if mem_cfg.get("enabled", True) else None,
            editable_exts=tuple(perm.get("editable_exts", [])),
            protected_substrings=tuple(perm.get("protected_substrings", [])),
            policy=self.policy,
            rag_kb=self.rag,
            protected_root=self.agent_root,
            approve_commands=self.approve_commands,
            todo_list=self.todo_list,
            ask_callback=self._ask_callback,
            approve_token_ttl=float(perm.get("approve_token_ttl", 0)),
            english_grades=cfg.get("english").get("grades").to_dict(),
            uploads_dir=os.path.join(self.agent_root, str(cfg.get("upload").get("dir", "data/uploads"))),
            learner_store=self.learner,
        )
        self.tool_map: dict[str, Tool] = {t.name: t for t in self._all_tools}
        # 运行时开关：工具调用默认开启（CLI/库默认），RAG 默认由构造参数决定（web 传入 False 则关闭）
        self._tools_enabled = bool(tools_enabled)
        self._rag_enabled = bool(rag_enabled) and self.rag is not None
        self._chain: ChainRuntime | None = None  # 教学链路运行时（v2.16 底座，见 core/chain.py）
        self._chain_text_parts: list[str] = []
        # tool:{name} 步纠错循环防护（2026-08-18 监控修复）：连续纯文本纠正计数 + 上轮文本重复检测
        self._chain_corr_step: str | None = None
        self._chain_corr_count = 0
        self._chain_last_text = ""
        self.messages: list[dict[str, Any]] = []
        # 压缩状态（outbound view 分离）：canonical 历史永不裁剪，压缩只推进边界 + 折叠摘要
        self._compaction_summary = ""  # 原始摘要文本（_outbound_messages 里包装成系统块）
        self._compaction_boundary = 0
        self._pruned_tools: set[int] = set()  # 已清空内容的旧工具消息（对象 id 集合），只影响发送视图
        self.phase = phase if phase in ("plan", "execute") else "plan"
        # prompt 素材文件缓存：key=路径，value=(mtime, content)，mtime 变化自动失效
        self._prompt_file_cache: dict[str, tuple[float, str]] = {}
        self.system_prompt = self._build_system_prompt()
        # 显式任务状态机（就业向：多步骤任务状态管理）
        self.state_machine = TaskStateMachine(
            self._phase_to_state()
        )
        # 会话自动保存/恢复（v2.5）：每轮对话落盘滚动会话，重启后恢复上下文
        self.autosave_enabled = bool(session_cfg.get("autosave", True))
        if self.autosave_enabled and not fresh:
            self._autorestore()

    @property
    def state(self) -> str:
        """当前工作流状态（idle/planning/pending_confirm/executing/rollback）。"""
        return self.state_machine.value

    # ---------- 阶段管理 ----------

    def _phase_to_state(self) -> AgentState:
        """当前阶段对应的工作态：plan → PLANNING，execute → EXECUTING。"""
        return AgentState.PLANNING if self.phase == "plan" else AgentState.EXECUTING

    @property
    def tools(self) -> list[Tool]:
        """当前暴露的工具集。工具调用关闭时为空；规划阶段只读，执行阶段全部；RAG 关闭时隐藏 rag_search。"""
        if not self._tools_enabled:
            return []
        if self.phase == "execute":
            base = list(self._all_tools)
        else:
            base = [t for t in self._all_tools if t.readonly]
        if not self._rag_enabled:
            base = [t for t in base if t.name != "rag_search"]
        manifest = self._persona_manifest(self.style)
        if manifest is not None and manifest.tools:
            # 工具白名单：manifest 声明 tools 时叠加过滤（阶段只读规则仍未覆盖到的那部分）
            allowed = set(manifest.tools)
            base = [t for t in base if t.name in allowed]
        if self._chain is not None and self._chain.active:
            # 教学链路（v2.16）：当前 step 的工具白名单再叠加过滤——
            # 数据驱动的「已有工具可见性」，非动态建工具（与三槽 ADR 的边界，见 core/chain.py）
            step_tools = self._chain.current_tools()
            if step_tools is not None:
                base = [t for t in base if t.name in step_tools]
        return base

    def _persona_manifest(self, style: str) -> PersonaManifest | None:
        """当前人格 manifest。优先注册表（含 imported_personas 热刷新条目，v2.14），
        回退直接读 prompts/personas/{style}.md（旧路径兼容）；缺失/非法返回 None。"""
        if style in (self._persona_registry or {}):
            return self._persona_registry[style]
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(here, "prompts", "personas", f"{style}.md")
        text = self._read_prompt_file(path)
        if not text:
            return None
        try:
            manifest = parse_persona(text, fallback_id=style, source=path)
            if manifest.id != style:
                raise ManifestError(f"{path}: frontmatter id（{manifest.id}）与文件名（{style}）不一致")
            return manifest
        except ManifestError as e:
            self.logger.warning("Persona manifest 无效，回退 styles.md: %s", e)
            return None

    @property
    def tools_enabled(self) -> bool:
        return self._tools_enabled

    def enable_tools(self, enabled: bool) -> bool:
        """运行时开关工具调用：关闭后 LLM 以纯文本模式回答（不传 tools），适合纯聊天场景。"""
        self._tools_enabled = bool(enabled)
        if not self._tools_enabled:
            # 工具关闭时阶段无工作流含义，状态机回空闲
            if self.state_machine.can_transit(AgentState.IDLE):
                self.state_machine.transit(AgentState.IDLE, reason="工具调用关闭")
        else:
            # 工具重新开启：从空闲回到当前阶段的对应工作态
            if self.state_machine.state == AgentState.IDLE:
                target = self._phase_to_state()
                self.state_machine.transit(target, reason="工具调用开启")
        return self._tools_enabled

    @property
    def rag_enabled(self) -> bool:
        return self._rag_enabled

    def enable_rag(self, enabled: bool) -> bool:
        """运行时开关 RAG 检索：关闭后 rag_search 从工具集隐藏、prompt 去掉 RAG 引导。"""
        if enabled and self.rag is None:
            return False  # 配置层已禁用（rag.enabled=false），无可开启的知识库
        self._rag_enabled = bool(enabled)
        self.system_prompt = self._build_system_prompt()
        if enabled and self.rag is not None:
            # 后台预加载 embedding 模型与向量索引，避免首次 rag_search 长时间阻塞
            threading.Thread(target=self.rag.warmup, daemon=True).start()
        return True

    def set_phase(self, phase: str) -> None:
        if phase not in ("plan", "execute"):
            raise ValueError(f"未知阶段: {phase}（可选 plan / execute）")
        if phase == self.phase:
            return
        old_phase = self.phase
        self.phase = phase
        self.system_prompt = self._build_system_prompt()
        # 阶段切换同步状态机（仅当工具调用开启时；纯文本聊天模式阶段无工作流含义）
        if self._tools_enabled:
            target = AgentState.PLANNING if phase == "plan" else AgentState.EXECUTING
            if self.state_machine.can_transit(target):
                self.state_machine.transit(target, reason=f"阶段切换 → {phase}")
        self.tracer.append(TraceEvent(
            ts=time.strftime("%Y-%m-%dT%H:%M:%S"),
            event_type="phase_change", surface="chat",
            summary=f"阶段切换 → {phase}",
            detail={"from": old_phase, "to": phase},
        ))
        self.events.emit(Event(EventType.PHASE_CHANGE, {"from": old_phase, "to": phase}))
        self.logger.info("阶段切换 → %s（状态 %s）", phase, self.state)

    # ---------- 教学链路（v2.16 底座，v2 信号驱动）----------

    def set_chain(self, chain: Chain) -> None:
        """激活教学链路：校验工具名 + 挂载 step prompt hook + 进入入口 step。

        组件加载语义 = 当前 step 的工具可见性（tools 属性过滤）+ 指令注入（pre-step hook）。
        推进由主循环按 step 声明的信号完成（complete_on/on_outcome/超时），
        链路生命周期绑定单次 chat()，任何退出路径都由 _chat_loop 的 finally 清零
        （对齐三槽「任务结束清零」）。引擎零教学观点——只执行声明的信号与迁移。
        """
        if self._chain is not None and self._chain.active:
            self.clear_chain()
        runtime = ChainRuntime(chain, known_tools=frozenset(self.tool_map))
        for w in chain.warnings:
            self.logger.warning("链路 %s: %s", chain.id, w)
        for t in runtime.unknown_tools:
            self.logger.warning("链路 %s 声明工具 %s 不在注册表，永不暴露", chain.id, t)
        self._chain = runtime
        self._chain_text_parts = []
        self._chain_corr_step = None
        self._chain_corr_count = 0
        self._chain_last_text = ""
        runtime.activate()
        self.add_step_hook("pre", self._chain_prompt_hook, name="chain-step")
        self._audit.record("chain_start", target=chain.id, detail={"name": chain.name, "entry": chain.entry})
        self.logger.info("教学链路激活: %s（%s）→ 入口 %s", chain.id, chain.name, chain.entry)

    def clear_chain(self) -> None:
        """卸载链路组件（工具过滤 + prompt hook + 计时器 + 当前步），链路生命周期清零。

        结束前把本次执行的每步日志回写 learner_store（chain-runs.json，学情画像被驱动）
        + audit 落库（忠实可观测）。幂等。"""
        if self._chain is not None:
            log = self._chain.step_log
            if log:
                try:
                    self.learner.append_chain_run({
                        "chain_id": self._chain.chain.id,
                        "chain_name": self._chain.chain.name,
                        "started_at": log[0].get("started_at"),
                        "steps": log,
                    })
                except OSError as e:
                    self.logger.warning("链路执行日志回写失败: %s", e)
            self._audit.record("chain_end", target=self._chain.chain.id,
                               detail={"steps": len(log)})
            self._chain.deactivate()
            self._chain = None
        self.remove_step_hook("pre", "chain-step")
        self._chain_corr_step = None
        self._chain_corr_count = 0
        self._chain_last_text = ""

    def chain_status(self) -> dict[str, Any] | None:
        """当前链路状态（未激活返回 None；含每步执行日志）。"""
        return self._chain.status() if self._chain is not None else None

    def _chain_prompt_hook(self, _turn_idx: int) -> str | None:
        """pre-step hook：链路活跃时返回当前 step 的指令段（无则 None，不注入）。

        附机械生成的白名单提示（来自 step.tools 数据，非教学观点）——阶段提示
        （phases.md）里的工具清单不适用于链路环节，模型在 plan 阶段会被它误导、
        只写文本不调工具（2026-08-18 实机监控：fresh 会话 plan 阶段 quiz 步从不调 ask_user）。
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
                "（其他工具调用会被拒绝；阶段提示中的工具清单不适用于教学链路环节，以本白名单为准）。"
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
        """链路状态变化通知（步骤迁移 / 聊天收尾）——可选回调，自由模式零调用。

        收尾时 _chat_loop 的 finally 已清零 → status 为 None，调用方据此收起状态展示。
        """
        if on_chain is not None:
            on_chain(self.chain_status())

    def _chain_final_text(self) -> str:
        """链路结束时的收尾文本：已产出文本的累积；空则给中性提示（引擎不编教学话术）。"""
        parts = [p for p in getattr(self, "_chain_text_parts", []) if p and p.strip()]
        return "\n\n".join(parts) if parts else "（教学链路完成）"

    def set_style(self, style: str) -> None:
        """切换教学性格（personas 注册的导师 id），重建 system prompt。

        切换会重置对话历史：模型对旧性格的自述（如「我平时用温润温和」）有强惯性，
        仅更新 system prompt 不足以覆盖；重置历史保证新性格立即生效。
        底层铁律（只读/权限/严谨性）由系统 prompt 固定，不随性格改变。
        """
        if style not in self.valid_styles:
            raise ValueError(f"未知教学人格: {style}（已注册: {' / '.join(sorted(self.valid_styles))}）")
        if style == self.style:
            return
        old_style = self.style
        self.style = style
        self.clear_chain()  # 链路绑定单次 chat()：切人格即卸载残留链路（2026-08-18 安全评审修复）
        self.memory.set_namespace(style)  # 导师层 L2 记忆切命名空间
        # tracer/profile 是用户层学情（ADR #19）——切导师不重建，画像/追踪跨导师连续
        self.system_prompt = self._build_system_prompt()
        # 放弃的对话不该复活：清旧导师 autosave，避免重启后 _latest_autosave 串场
        if self.autosave_enabled:
            try:
                self._session_mgr.clear_autosave(old_style)
            except OSError:
                pass
        self._reset_context_state()  # 对话上下文状态单一来源（含状态机）
        self.tracer.append(TraceEvent(
            ts=time.strftime("%Y-%m-%dT%H:%M:%S"),
            event_type="style_change", surface="chat",
            summary=f"切换教学人格 → {style}",
            detail={"from": old_style, "to": style},
        ))
        self.events.emit(Event(EventType.STYLE_CHANGE, {"from": old_style, "to": style}))
        self.logger.info("教学性格切换 → %s（重置会话历史，切换记忆库）", style)

    @property
    def phase_prompt(self) -> str:
        """注入当前阶段的约束指令（来自 prompts/phases.md 对应段落）。"""
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(here, "prompts", "phases.md")
        if not os.path.isfile(path):
            return f"\n\n# 当前阶段：{self.phase}\n（未找到 phases.md 阶段指令）"
        text = self._read_prompt_file(path)
        section_title = f"## 规划阶段" if self.phase == "plan" else f"## 执行阶段"
        start = text.find(section_title)
        if start < 0:
            return f"\n\n# 当前阶段：{self.phase}"
        # 找到下一个二级标题
        nxt = text.find("\n## ", start + 3)
        section = text[start:nxt if nxt > 0 else len(text)]
        return f"\n\n# 当前阶段：{self.phase}\n{section.strip()}"

    # ---------- 装配 ----------

    def _read_prompt_file(self, path: str) -> str:
        """带 mtime 缓存的 prompt 素材读取：文件未变则返回缓存内容，避免反复读盘。"""
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return ""
        cached = self._prompt_file_cache.get(path)
        if cached is not None and cached[0] == mtime:
            return cached[1]
        try:
            with open(path, encoding="utf-8") as f:
                content = f.read()
        except OSError:
            content = ""
        self._prompt_file_cache[path] = (mtime, content)
        return content

    def _build_system_prompt(self) -> str:
        persona = self._load_persona(self.config.get("agent").get("persona_path"))
        skills = self._load_skills(self.style)
        style_block = self._load_style(self.style)
        memory_index = self.memory.as_index() if self.config.get("memory").get("enabled", True) else ""
        memory_block = (
            "\n\n# 记忆库索引（长记忆沉淀，可用 memory_search 检索详情）\n\n" + memory_index
            if memory_index and not memory_index.startswith("（")
            else ""
        )
        rag_block = ""
        if self._rag_enabled:
            rag_block = (
                "\n\n# RAG 知识库\n\n"
                "讲概念/原理/事实类问题，且当前知识库（RAG 目录）中有相关资料时，"
                "**必须先调用 rag_search 检索对应内容**，引用原文再展开讲解，不要凭空发挥。"
                "检索结果会带来源文档/章节。若 rag_search 无结果，再改用 read 读源码或文档。"
            )
        profile_block = self.profile.as_prompt_block()
        return build_system_prompt(
            self.project_root,
            persona=persona,
            extra_skills=skills + style_block + memory_block + rag_block + profile_block + self.phase_prompt,
        )

    def _load_style(self, style: str) -> str:
        manifest = self._persona_manifest(style)
        if manifest is not None:
            return format_persona_block(manifest)
        return f"\n\n# 当前人格：{style}"

    def _load_persona(self, path: str | None) -> str:
        if path:
            return self._read_prompt_file(path).strip()
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        default = os.path.join(here, "prompts", "system.md")
        return self._read_prompt_file(default).strip()

    def _load_skills(self, style: str) -> str:
        """按当前导师的绑定技能清单，把对应技能指令注入 system prompt。

        技能清单来源（v2.14）：manifest.skills（自定义导入导师声明）优先，
        回退 YAML 的 mentors.<namespace>.skills；skills_dir 未配置时
        落在智能体包根 prompts/skills（自包含）。
        """
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        base = os.path.join(here, "prompts", "skills")
        cfg_dir = self.config.get("agent").get("skills_dir")
        if cfg_dir:
            base = cfg_dir if os.path.isabs(cfg_dir) else os.path.join(here, cfg_dir)
        namespace = style
        manifest = self._persona_manifest(style)
        if manifest is not None and manifest.skills:
            names = list(manifest.skills)
        else:
            mentors = self.config.get("mentors").to_dict()
            names = (mentors.get(namespace) or {}).get("skills") or []
        parts: list[str] = []
        for skill in names:
            path = os.path.join(base, f"{skill}.md")
            if os.path.isfile(path):
                parts.append(f"## 技能：{skill}")
                parts.append(self._read_prompt_file(path).strip())
        if not parts:
            return ""
        return "\n\n" + "\n\n".join(parts)

    # ---------- 工具执行 ----------

    def _default_confirm(self, name: str, args: dict[str, Any]) -> bool:
        """默认确认回调：CLI 场景用 input() 交互，Web 可注入自己的回调替代。"""
        detail = args.get("command") or args.get("path") or json.dumps(args, ensure_ascii=False)
        try:
            resp = input(f"[确认] 执行 {name}: {detail}\n[y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False
        return resp in ("y", "yes")

    def _default_ask(self, question: str, options: list[str], multi: bool, allow_skip: bool) -> dict:
        """默认提问回调：CLI 场景打印选项等待输入，Web 可注入自己的回调替代。"""
        print(f"\n📋 {question}")
        letters = "ABCDEFGHIJ"
        for i, opt in enumerate(options):
            print(f"  {letters[i] if i < len(letters) else i+1}. {opt}")
        if allow_skip:
            print("  输入 'skip' 跳过")
        if multi:
            print("  (多选: 用逗号分隔，如 A,C)")
        try:
            resp = input("你的选择: ").strip()
        except (EOFError, KeyboardInterrupt):
            return {"skipped": True}
        if allow_skip and resp.lower() == "skip":
            return {"skipped": True}
        return {"answer": resp, "skipped": False}

    def _execute_tool(self, name: str, arguments: dict[str, Any], cancel_event: threading.Event | None = None) -> str:
        ts = time.strftime("%Y-%m-%dT%H:%M:%S")
        surface = "code" if name in ("read", "grep", "list", "run", "edit", "write") else (
            "memory" if name.startswith("memory_") else (
                "quiz" if name.startswith("quiz_") else "chat"
            )
        )
        if name == "rag_search" and not self._rag_enabled:
            return "RAG 知识库已关闭，无法检索。可在界面右上角重新开启 RAG。"
        # 执行层白名单校验（v2.14）：schema 暴露层过滤之外的最后防线——
        # 阶段（plan 只读）/ manifest.tools（导师白名单）之外的调用在这里被拒，
        # 防止模型偶发调用 schema 之外的已知工具名绕过暴露层。
        # 工具调用关闭（或最小测试 stub 未建暴露集）时 allowed 为空 → 校验跳过
        allowed = {t.name for t in self.tools} if getattr(self, "_tools_enabled", None) else set()
        if allowed and name not in allowed:
            self.logger.warning("工具 %s 不在当前暴露集（阶段=%s）内，已拒绝", name, self.phase)
            return f"工具 {name} 当前不可用（阶段: {self.phase}）。请改用当前可用的工具或切换阶段。"
        self.tracer.append(TraceEvent(
            ts=ts, event_type="tool_call", surface=surface,
            summary=f"{name} {json.dumps(arguments, ensure_ascii=False)[:120]}",
            detail={"tool": name, "args": {k: str(v)[:200] for k, v in arguments.items()}},
        ))
        tool = self.tool_map.get(name)
        if not tool:
            return f"未知工具: {name}"
        # 参数校验：非法参数在进入 handler 前被拒绝（工业标准）
        if not isinstance(arguments, dict):
            return f"参数应为 object，收到 {type(arguments).__name__}"
        err = tool.validate(arguments)
        if err:
            self.logger.warning("工具 %s 参数校验失败: %s", name, err)
            self.events.emit(Event(EventType.ERROR, {"source": name, "message": f"参数校验失败: {err}"}))
            return f"参数校验失败: {err}"
        # doom-loop 检测（对齐 OpenCode）：连续 threshold 次同工具同参数 → veto 跳过执行，
        # 返回引导性提示让模型换方案——重复调用不会得到不同结果，只会烧 token
        args_json = json.dumps(arguments, sort_keys=True, ensure_ascii=False)
        if self.doom_loop_threshold > 0:
            # 历史已含最近 threshold-1 条；若它们全部与本次调用相同，则本次是第 threshold 次
            recent = list(self._tool_call_history)[-(self.doom_loop_threshold - 1):]
            if len(recent) == self.doom_loop_threshold - 1 and all(call == (name, args_json) for call in recent):
                veto = (
                    f"[doom-loop] 已连续 {self.doom_loop_threshold} 次以相同参数调用 {name}，"
                    "重复执行不会得到不同结果。请停止重复调用，改用其他方案，"
                    "或向学生说明当前卡点并给出下一步建议。"
                )
                self.logger.warning("doom-loop veto: %s（连续 %d 次同参数）", name, self.doom_loop_threshold)
                self.events.emit(Event(EventType.TOOL_VETO, {"name": name, "arguments": arguments, "reason": veto}))
                # 前置纠正：下一次请求前以 system 指令再强调一次（工具结果易被模型忽略）
                self._pending_correction = (
                    f"你刚才对 {name} 的重复调用已被拦截（相同参数连续 {self.doom_loop_threshold} 次）。"
                    "禁止再次调用同一工具同一参数。请改用其他方案，或直接向学生说明当前卡点、给出建议的下一步。"
                )
                return veto
        self._tool_call_history.append((name, args_json))
        # 交互确认工具（run/edit/write）进入 PENDING_CONFIRM，确认后回执行态；
        # 命令审批场景（approve_commands）下 run 同样视为待确认操作
        if (self.interactive_confirm or (self.approve_commands and name == "run")) and name in {"run", "edit", "write"}:
            if self.state_machine.can_transit(AgentState.PENDING_CONFIRM):
                self.state_machine.transit(AgentState.PENDING_CONFIRM, reason=f"工具 {name} 待确认")
            # 审批请求留痕（审计轨迹：何时对什么工具请求了人工确认）
            self.events.emit(Event(EventType.CONFIRM_REQUIRED, {"tool": name, "arguments": arguments}))
        for hook_name, hook in list(self._tool_hooks_pre.items()):
            try:
                veto = hook(name, arguments)
                if veto is not None:
                    # 安全拒绝留痕（审计轨迹：谁在什么时候拒绝了什么、为什么）
                    self.events.emit(Event(EventType.TOOL_VETO, {"name": name, "arguments": arguments, "reason": veto}))
                    return veto
            except Exception:  # noqa: BLE001 — 单个 hook 异常不阻断执行
                self.logger.warning("PreToolUse hook 异常（%s）: %s", hook_name, hook)
        # 注入当前请求的取消信号：长耗时工具（grep 等）据此实现真正可中断（v2.16）
        set_tool_cancel(cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            return "已中断（用户停止）"
        try:
            result = tool.handler(arguments)
        except ValueError as e:
            self.logger.warning("工具 %s 参数错误: %s", name, e)
            # 异常路径提前 return 不经 post hook——此处直接发 ERROR 事件补审计缺口
            self.events.emit(Event(EventType.ERROR, {"source": name, "message": f"参数错误: {e}"}))
            return f"参数错误: {e}"
        except Exception as e:  # noqa: BLE001 - 工具异常注入上下文而非中断
            self.logger.error("工具 %s 执行异常: %s", name, e)
            self.events.emit(Event(EventType.ERROR, {"source": name, "message": f"工具执行异常: {e}"}))
            return f"工具执行异常: {e}"
        finally:
            set_tool_cancel(None)
            # 确认工具执行完毕：从 PENDING_CONFIRM 回到对应工作态
            if (self.interactive_confirm or (self.approve_commands and name == "run")) and name in {"run", "edit", "write"}:
                target = self._phase_to_state()
                if self.state_machine.can_transit(target):
                    self.state_machine.transit(target, reason=f"工具 {name} 确认完成")
        # 关键操作落日志（修改/运行/记忆）
        if name in {"edit", "run", "memory_save"}:
            self.logger.info("工具 %s args=%s", name, json.dumps(arguments, ensure_ascii=False)[:500])
        for hook_name, hook in list(self._tool_hooks_post.items()):
            try:
                hook(name, arguments, result)
            except Exception:  # noqa: BLE001
                self.logger.warning("PostToolUse hook 异常（%s）: %s", hook_name, hook)
        return result

    # ---------- 流式生成（共享核心） ----------

    def _stream_turn(
        self, on_text: Callable[[str], None], allow_tools: bool = True,
        on_reason: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> tuple[dict[int, dict[str, Any]], str, str]:
        """发起一次 LLM 调用，流式收集文本、tool_calls 与 finish_reason。

        allow_tools=False 时以纯文本模式调用（不传 tools），
        用于强制收尾阶段，防止模型无限调用工具。
        on_reason：v4 思考模型流式输出 reasoning_content 时回调（前端"思考中…"指示）。
        cancel_event：置位即中断流式迭代——⏹ 停止在单个长响应内也生效
        （此前只在轮次边界检查，v4 思考模式下单响应可达分钟级，停止看似失灵）。
        返回的 finish_reason（最后一个带 choices 的 chunk）供循环做终止判定——
        provider 存在「stop 却带不完整 tool_calls」的边界（截断产物），
        只认 tool_calls 有无会陷入空 assistant/400 循环（对齐 OpenCode 的兼容处理）。
        """
        # 发送视图 = system prompt + 压缩视图（摘要 + 原文尾部）；修复放在视图副本上，
        # canonical 历史不因发送前的修复被改写
        self._repair_messages()
        outbound = self._repair_list(list(self._outbound_messages()))
        messages = [{"role": "system", "content": self.system_prompt}, *outbound]
        tools = [t.schema() for t in self.tools] if (allow_tools and self._tools_enabled) else None
        response = self.llm.chat_stream(messages, tools=tools)
        tool_calls: dict[int, dict[str, Any]] = {}
        text_parts: list[str] = []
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
            elif getattr(delta, "reasoning_content", None) and on_reason is not None:
                on_reason(delta.reasoning_content)
            if getattr(delta, "tool_calls", None):
                for tc in delta.tool_calls:
                    slot = tc.index
                    entry = tool_calls.setdefault(slot, {"id": "", "name": "", "arguments": ""})
                    # 流式下 id/name 可能被 provider 重复发送，只在首次设置；arguments 分片累加
                    if tc.id and not entry["id"]:
                        entry["id"] = tc.id
                    if tc.function and tc.function.name and not entry["name"]:
                        entry["name"] = tc.function.name
                    if tc.function and tc.function.arguments:
                        entry["arguments"] += tc.function.arguments
        if finish_reason == "length":
            self.logger.warning("LLM 输出被 max_tokens 截断（finish_reason=length）")
        return tool_calls, "".join(text_parts), finish_reason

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
    ) -> tuple[dict[int, dict[str, Any]], str, str]:
        """_stream_turn + 上下文超限恢复闭环（对齐 dsh 的 request-error → 重试轮）。

        provider 报超限时：prune 旧工具输出 + 强制压缩历史；仅在清理/摘要确有推进时
        重试一次（否则原错误权威上抛——重复重试不会得到不同结果）。
        请求失败发生在 _stream_turn 内部，canonical 消息尚未 append，重试前无需修复。
        已取消（cancel_event 置位）时不重试。
        """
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

    def _append_assistant(self, text: str, tool_calls: dict[int, dict[str, Any]]) -> None:
        # 只保留完整可执行的 tool_calls（id + name 必须齐全），
        # 否则 assistant 消息带 tool_calls 却无对应 tool 结果 → 下次请求 400
        valid = [tc for tc in tool_calls.values() if tc["id"] and tc["name"]]
        # 空消息（无文本且无有效 tool_calls）会触发 provider 400：
        # "Invalid assistant message: content or tool_calls must be set"——源头跳过
        if not (text and text.strip()) and not valid:
            self.logger.warning("跳过空 assistant 消息（无文本且无有效 tool_calls）")
            return
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": text or None}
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
    ) -> tuple[list[tuple[str, str]], str | None]:
        """执行工具并把结果追加进消息历史。

        返回 (结果摘要列表, run_失败错误信息)。若本轮 run 工具执行失败，
        返回失败信息供主循环触发调试重试。

        v2.5: on_tool_start(tcid, name, args_str) 在工具执行前立即推送，
        前端可渲染加载态；on_tool(tcid, name, args_str, status) 完成后替换
        （status: success/failed/interrupted，v2.13 工具终态化）。
        v2.13: cancel_event 置位时，未执行工具补「interrupted by user」结果消息
        （OpenWorker 模式——杜绝孤儿 tool_calls，durable-resume 不重提示）。
        """
        results: list[tuple[str, str]] = []
        run_failure: str | None = None
        for tc in tool_calls.values():
            if not tc["id"] or not tc["name"]:
                continue
            tcid = tc["id"]
            name = tc["name"]
            try:
                arguments = json.loads(tc["arguments"]) if tc["arguments"] else {}
            except json.JSONDecodeError:
                arguments = {}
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
                self.logger.info("工具 %s 未执行（已停止，补中断结果）", name)
                continue

            # 流式通知：工具开始执行（前端渲染 loading 骨架）
            if on_tool_start:
                on_tool_start(tcid, name, args_str)
            self.events.emit(Event(EventType.TOOL_START, {"id": tcid, "name": name, "args": args_str}))

            result = self._execute_tool(name, arguments, cancel_event=cancel_event)
            status = self._tool_status(result)

            # 流式通知：工具执行完成（前端替换为完整条目，带终态）
            if on_tool:
                on_tool(tcid, name, args_str, status)
            # v2.15 render 产物：结果里的 /data/generated/ 图像直接推送前端渲染
            # （工具结果只回给 LLM、不进聊天渲染链路，图像必须在执行时即推）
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
        return results, run_failure

    @staticmethod
    def _tool_status(result: str) -> str:
        """工具结果终态判定（轻量事件终态化）：失败前缀标记 → failed，其余 success。"""
        failed_markers = (
            "[run-failed]", "工具执行异常", "参数错误", "参数校验失败",
            "该命令包含被禁止", "用户拒绝了命令审批", "安全拒绝",
            "[doom-loop]", "路径越出", "受保护区域", "禁止修改此类型文件",
        )
        if any(result.startswith(m) for m in failed_markers):
            return "failed"
        return "success"

    @staticmethod
    def _is_run_failure(result: str) -> bool:
        """判断 run 工具结果是否失败（用于调试闭环）。

        run 工具在失败时返回结构化标记 "[run-failed] "；此处优先匹配该标记，
        旧标记保留作为防御性兜底（兼容历史记忆/回放场景）。
        """
        if result.startswith("[run-failed] "):
            return True
        markers = ("安全拒绝", "超时", "命令执行失败", "执行出错", "命令不存在", "Traceback", "Error", "error:")
        return any(m in result for m in markers)

    # ---------- 主循环 ----------

    # 压缩状态（OpenWorker 模式：canonical 历史永不修改）：
    # self.messages 是完整落盘历史；_compaction_boundary 之前的消息被折叠进
    # _compaction_summary，发送给模型的 outbound view = 摘要块 + boundary 后的原文尾部。

    def _build_outbound_view(
        self,
        messages: list[dict[str, Any]],
        boundary: int,
        summary: str,
        pruned: set[int],
    ) -> list[dict[str, Any]]:
        """发送视图的纯实现（Model-visible ⟺ logged 不变量：视图 = 纯函数(canonical, 状态)）。

        head = 压缩摘要块（若已压缩）；tail = 边界后原文，prune 过的工具结果替换占位标记。
        纯函数保证：同一 (messages, boundary, summary, pruned) 必产出相同视图——
        任何代码路径都不得绕过此函数直接拼发送消息。
        """
        head: list[dict[str, Any]] = []
        if summary:
            head.append({
                "role": "system",
                "content": (
                    "[上下文摘要 — 早期对话已压缩]\n\n"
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
        return head + tail

    def _outbound_messages(self) -> list[dict[str, Any]]:
        """发送视图：压缩摘要块（若已压缩）+ 边界后的原文尾部。

        canonical 历史（self.messages）永不被裁剪——落盘会话保持完整可追溯，
        裁剪只影响发给模型的部分（对齐 OpenWorker/OpenCode compaction 设计）。
        prune 过的旧工具结果在视图里替换为占位标记（canonical 仍保留原文）。
        """
        return self._build_outbound_view(
            self.messages, self._compaction_boundary, self._compaction_summary, self._pruned_tools,
        )

    def _prune_tool_outputs(self, protect_turns: int = 2) -> int:
        """压缩前免费释放：清空最近 protect_turns 轮之外的旧工具结果。

        对齐 OpenCode 的 prune：工具输出通常是上下文大头，机械清空无需 LLM。
        只标记在 _pruned_tools（发送视图里替换），canonical 历史不动。
        返回本次新清空的字符数。

        ⚠️ user 消息不足 protect_turns 条时全部保护（boundary=0）——单条用户消息
        长任务（如数文件：1 条 user + 几十轮工具调用）若按旧默认值 len(msgs)
        会把模型正在累积的工具结果全部清成占位符，导致任务无法继续（真实事故）。
        """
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
        """实测 token 触发（对齐 OpenCode）：上次请求的 prompt_tokens 达到输入预算时，
        即使字符计数未超限也压缩。usage 来自 provider 上报，比字符启发式准确。"""
        usage = getattr(self.llm, "last_usage", None)
        if usage is None or usage.prompt_tokens <= 0:
            return False
        budget = int(self.llm.config.resolve_route().context_tokens * 0.8)
        return usage.prompt_tokens >= budget

    @staticmethod
    def _chars(messages: list[dict[str, Any]]) -> int:
        return sum(len(str(m.get("content", ""))) for m in messages)

    def _trim_history(
        self, on_text: Callable[[str], None] | None = None, allow_llm: bool = True,
        force: bool = False,
    ) -> None:
        """对话历史管理：超限检测 → prune 免费清理 → LLM 压缩 → 边界推进兜底。

        canonical 历史（self.messages）永不修改；压缩只推进 _compaction_boundary
        并把早期内容折叠进 _compaction_summary（锚定摘要，更新式合并而非拼接）。
        触发条件双通道：字符计数超限，或上次实测 prompt_tokens 达到输入预算。
        上下文未超限时直接返回——prune 只在超限后执行（见 prune-only-when-over 修复）。
        force=True 跳过未超限早退（provider 已报超限的恢复场景，本地启发式可能低估）。
        on_text 提供时在压缩开始前推送可见提示（LLM 往返秒级，避免用户误以为卡死）。
        allow_llm=False 时跳过压缩直接推进边界（服务启动恢复场景）。
        """
        if self.max_history_chars <= 0:
            return
        self._repair_messages()

        # 先判断是否超限——上下文远未超限时绝不 prune（曾在 7% 占用时每轮清空旧工具
        # 结果，毁掉模型正在累积的目录列表等数据，导致长任务"拿不到数据"）。
        over_chars = self._chars(self._outbound_messages()) > self.max_history_chars
        over_tokens = self._token_budget_exceeded()
        if not force and not over_chars and not over_tokens:
            return

        # 阶段 0：prune——机械清空旧工具输出（免费释放大头，可能直接免掉 LLM 压缩）
        self._prune_tool_outputs()
        over_chars = self._chars(self._outbound_messages()) > self.max_history_chars
        over_tokens = self._token_budget_exceeded()
        if not force and not over_chars and not over_tokens:
            return

        # 阶段 1：LLM 压缩（锚定摘要：总结尚未折叠部分的前缀，保留最近 keep_recent 条原文）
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

        # 阶段 2：边界推进兜底（无 LLM）：按「assistant + 连续 tool 响应」成块跳过早期消息，
        # canonical 历史不动，只前移边界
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
        """发送给 LLM 前保证消息历史一致（双向修复，循环至不动点）：

        1) 摘除 assistant 中缺少 tool 响应的 tool_calls
           （否则 API 400: "insufficient tool messages following tool_calls"）
        2) 删除前无 assistant(tool_calls) 配对的孤儿 tool 消息
           （否则 API 400: "tool must be a response to a preceding tool_calls"）
        """
        self._repair_list(self.messages)

    def _repair_list(self, msgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """对任意消息列表执行一致性修复（原地），返回该列表。"""
        for _ in range(4):  # 有限迭代：两类修复互为因果，正常 2 遍内稳定
            removed = self._strip_orphan_calls(msgs)
            purged = self._purge_orphan_tools_once(msgs)
            if not removed and not purged:
                break
        # 兜底清扫：删除 content 为空且无 tool_calls 的 assistant 消息
        #（历史脏数据 / autorestore 加载 / 压缩边界残留——任何来源的空消息都会触发 provider 400）
        for i in range(len(msgs) - 1, -1, -1):
            m = msgs[i]
            if m.get("role") == "assistant" and not m.get("content") and not m.get("tool_calls"):
                self.logger.warning("移除空 assistant 消息（assistant #%d）", i)
                del msgs[i]
        return msgs

    def _strip_orphan_calls(self, msgs: list[dict[str, Any]]) -> int:
        """摘除 assistant 消息中无 tool 响应配对的 tool_calls；摘除后成为空消息的整条删除。

        空 assistant 消息（content 为空且无 tool_calls）会触发 provider 400：
        "Invalid assistant message: content or tool_calls must be set"。
        返回摘除数。
        """
        removed = 0
        to_delete: list[int] = []
        for i, m in enumerate(msgs):
            if m.get("role") != "assistant" or not m.get("tool_calls"):
                continue
            responded: set[str] = set()
            for j in range(i + 1, len(msgs)):
                nxt = msgs[j]
                if nxt.get("role") in ("assistant", "user"):
                    break  # 只认紧接的连续 tool 块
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
                    to_delete.append(i)  # 空壳整条删除，不残留 content=None 消息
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
            # 向前查找最近的 assistant 消息是否包含对应 tool_call_id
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
                    break  # 只查到最近一个 assistant
            if orphaned:
                self.logger.warning("移除孤儿 tool 消息（tool_call_id=%s）", tc_id)
                del msgs[i]
                purged += 1
            else:
                i += 1
        return purged

    def _maybe_synthesize_profile(self) -> None:
        """检查是否需要更新 L3 学习者画像，如需则后台线程触发 LLM 综合。

        后台化原因：综合是一次完整 LLM 调用（秒级），同步执行会拖住轮尾的
        done 事件，前端长时间 busy——改为发线程后立即返回，不阻塞对话。
        锁保证同一时刻只有一次综合在跑（并发多轮时只跑第一个）。
        """
        event_count = self.tracer.event_count()
        if not self.profile.needs_update(event_count, threshold=20):
            return
        recent = self.tracer.recent_events(n=30)
        if not recent:
            return
        lock = getattr(self, "_profile_synth_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._profile_synth_lock = lock
        if not lock.acquire(blocking=False):
            return  # 已有一次综合在跑，跳过本轮

        def _run() -> None:
            try:
                self._synthesize_profile(recent, event_count)
            finally:
                lock.release()

        threading.Thread(target=_run, daemon=True).start()

    def _synthesize_profile(self, recent: list[dict], event_count: int) -> None:
        summary_lines = []
        for e in recent:
            surface_icon = {"chat": "💬", "code": "🔧", "quiz": "📝", "memory": "🧠"}.get(e.get("surface", ""), "")
            summary_lines.append(
                f"- [{e.get('ts', '')[:16]}] {surface_icon} {e.get('summary', '')}"
            )
        prompt = (
            "基于以下今日学习活动记录，更新学习者画像（learner-profile.md）:\n\n"
            + "\n".join(summary_lines)
            + "\n\n请用简短中文总结（Markdown 格式，每类 3-5 条要点）:\n"
            "# 今日学习主题\n# 强项\n# 弱项\n# 学习偏好\n# 下一步建议"
        )
        try:
            messages = [
                {"role": "system", "content": "你是学习分析助手，根据活动记录总结学习者档案。只输出 Markdown。"},
                {"role": "user", "content": prompt},
            ]
            response = self.llm.chat(messages) if hasattr(self.llm, "chat") else None
            if not response:
                # 降级：用 chat_stream 收集
                parts: list[str] = []
                for chunk in self.llm.chat_stream(messages):
                    if chunk.choices and chunk.choices[0].delta.content:
                        parts.append(chunk.choices[0].delta.content)
                response = "".join(parts)
            if response and response.strip():
                self.profile.write(response.strip())
                self.logger.info("L3 学习者画像已自动更新（%d 条事件）", event_count)
        except Exception:  # noqa: BLE001 - 画像合成失败不阻断主流程
            self.logger.debug("L3 画像合成跳过（LLM 不可用或失败）")

    def _reset_context_state(self) -> None:
        """对话上下文状态的统一清理（"卸载即回卷"，对齐 dsh 的 effect unwind）。

        切导师（set_style）与手动重置（reset）共用此清单——清理逻辑单一来源，
        新增运行时状态必须在此登记，否则生命周期不对称会再漏。
        注意：autosave 清理不在此处（reset 清当前 style，set_style 清旧 style，语义不同）。
        """
        self.messages = []
        self._compaction_summary = ""
        self._compaction_boundary = 0
        self._pruned_tools = set()
        self._tool_call_history.clear()
        self._pending_correction = None
        self.state_machine.reset()

    def reset(self) -> None:
        self.clear_chain()  # 链路绑定单次 chat()：重置对话即卸载残留链路（2026-08-18 安全评审修复）
        self._reset_context_state()
        # 手动重置后清除自动保存，避免下次启动把已放弃的对话又恢复回来
        if self.autosave_enabled:
            try:
                self._session_mgr.clear_autosave(self.style)
            except OSError:
                pass
        self.logger.info("会话已重置（自动保存已清除）")

    def usage_summary(self, days: int = 7, all_users: bool = False) -> dict[str, Any]:
        """LLM 流量用量按日聚合（请求数 / token），供 /api/usage 与运营分析使用。

        all_users=True 返回全量（管理员视图）；否则仅本用户（v2.14 账户隔离）。
        """
        return self._meter.summary(days=days, user_id=None if all_users else self.user_id)

    def usage_today(self, all_users: bool = False) -> dict[str, Any]:
        """今日（自然日）用量聚合——UI「今日Token总量」数据源，午夜自动归零。

        all_users=True 返回全量（管理员视图）；否则仅本用户（v2.14 账户隔离）。
        """
        return self._meter.today(user_id=None if all_users else self.user_id)

    def context_usage(self) -> dict[str, Any]:
        """当前上下文占用（发送视图字符数 / 压缩上限 / 百分比），供 UI 计量条展示。

        进度条按模型完整上下文窗口计：压缩触发点 = 窗口 80%
        （max_history_chars = context_tokens × 1.2 × 0.8，实测 token 触发同为 0.8×context_tokens），
        即进度条 80% 处触发压缩。
        """
        chars = len(self._compaction_summary) + self._chars(self.messages[self._compaction_boundary:])
        max_chars = self.max_history_chars
        window_chars = int(max_chars / 0.8) if max_chars > 0 else 0
        percent = round(chars / window_chars * 100, 1) if window_chars > 0 else 0.0
        return {
            "chars": chars,
            "max_chars": max_chars,
            "window_chars": window_chars,
            "percent": min(percent, 100.0),
        }

    def audit_query(self, days: int = 7, limit: int = 200, event_type: str = "", all_users: bool = False) -> list[dict[str, Any]]:
        """安全审计轨迹查询（最新在前），供 /api/audit 与运营审计使用。

        all_users=True 返回全量（管理员视图）；否则仅本用户（v2.14 账户隔离）。
        """
        return self._audit.query(
            days=days, limit=limit, event_type=event_type,
            user_id=None if all_users else self.user_id,
        )

    # -----------------------------------------------------------------
    # 会话自动保存/恢复（v2.5）
    # -----------------------------------------------------------------

    def _autorestore(self) -> None:
        """服务重启后自动恢复最近的自动保存会话（messages + phase + style）。"""
        data = self._session_mgr.load_autosave(self.style)
        if not data:
            # 当前 style 无 autosave：跨 style 找最近的非空会话（上次可能是别的导师）
            data = self._latest_autosave()
        if not data:
            return
        messages = data.get("messages", [])
        if not messages:
            return
        self.messages = messages
        self._compaction_summary = ""
        self._compaction_boundary = 0
        self._pruned_tools = set()
        phase = data.get("phase", "plan")
        if phase in ("plan", "execute"):
            self.phase = phase
        saved_style = data.get("style", "")
        if saved_style in self.valid_styles and saved_style != self.style:
            # 切换记忆命名空间与 persona（不重置历史——set_style 会重置，这里直接对齐命名空间）
            self.style = saved_style
            self.memory.set_namespace(saved_style)
            # tracer/profile 是用户层学情（ADR #19），跨导师不重建
        self.system_prompt = self._build_system_prompt()
        self.state_machine = TaskStateMachine(self._phase_to_state())
        # 历史锚定修复：恢复的历史里可能含 agent 旧的能力陈述（如「我删不了文件」），
        # 会压制当前工具能力——注入一条内部指令以当前系统提示为准。
        self.messages.append({
            "role": "system",
            "content": (
                "[会话恢复 — 内部提示，不要对用户输出这段话]\n"
                "这是从上次会话恢复的历史记录。其中若包含对自身能力的旧描述"
                "（如「不能删除文件」「没有某某工具」），一律以当前工具清单和系统提示为准，"
                "它们可能已经过时。按用户当前请求实际调用可用工具，需要审批的操作会弹窗确认。"
            ),
        })
        # 上下文健康：恢复的历史消息先做一致性修复（孤儿 tool 等），
        # 超长时走硬截断（启动期不做 LLM 压缩，避免阻塞服务启动）。
        self._repair_messages()
        self._trim_history(allow_llm=False)
        self.logger.info(
            "已自动恢复会话（%s，%d 条消息，阶段 %s，导师 %s）",
            data.get("title", "未命名"), len(messages), self.phase, self.style,
        )

    def _latest_autosave(self) -> dict[str, Any] | None:
        """跨 style 找消息数最多的 autosave（服务重启后导师可能是别的）。"""
        best: dict[str, Any] | None = None
        best_count = 0
        for st in self.valid_styles:
            data = self._session_mgr.load_autosave(st)
            if not data:
                continue
            count = len(data.get("messages", []))
            if count > best_count:
                best, best_count = data, count
        return best

    def _autosave(self) -> None:
        """当前对话写入滚动自动保存文件（每轮 chat 结束调用）。"""
        if not self.autosave_enabled or not self.messages:
            return
        title = ""
        for m in self.messages:
            if m.get("role") == "user":
                title = str(m.get("content", ""))[:100]
                break
        try:
            self._session_mgr.save_autosave(
                messages=self.messages,
                style=self.style,
                phase=self.phase,
                title=title,
            )
        except OSError:
            self.logger.debug("自动保存失败（IO 错误），跳过")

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
    ) -> str:
        """单轮用户消息 → 可能多轮工具调用 → 返回最终文本。

        输入排队（P1）：全程持 _chat_lock——并发/排队请求串行化，消息顺序 = 到达顺序；
        排队期间被取消的消息（cancel_event 已置位）拿锁后直接跳过，不污染历史。
        调试闭环：run 工具失败时，把失败信息与"换方案重试"指令回注上下文，
        最多重试 max_debug_rounds 轮（防死循环）。
        状态机：收到任务进入 PLANNING/EXECUTING，工具调用时保持执行态，
        本轮结束回到 IDLE（多轮对话逐轮迁移，避免长任务卡死状态）。
        cancel_event：客户端断开/取消时置位，在轮次边界提前终止
        （终止当前 LLM 调用之前已 append 的消息由 _repair_messages 兜底修复）。
        """
        with self._chat_lock:
            if cancel_event is not None and cancel_event.is_set():
                self.logger.info("对话已取消（排队消息在开始前被取消），跳过")
                return ""
            return self._chat_locked(
                user_message,
                on_stream=on_stream, on_tool=on_tool, on_todo=on_todo,
                on_tool_start=on_tool_start, cancel_event=cancel_event,
                on_reasoning=on_reasoning, on_image=on_image, on_chain=on_chain,
            )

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
    ) -> str:
        """chat 的锁内实现（调用方请走 chat()，锁与取消语义在那里）。"""
        on_text = on_stream or (lambda _: None)
        on_tool_cb = on_tool or (lambda *_: None)
        self.messages.append({"role": "user", "content": user_message})
        self.tracer.append(TraceEvent(
            ts=time.strftime("%Y-%m-%dT%H:%M:%S"),
            event_type="user_msg", surface="chat",
            summary=user_message[:200],
            detail={"length": len(user_message)},
        ))
        self._trim_history(on_text)
        # 进入工作状态：plan 阶段 → PLANNING，execute 阶段 → EXECUTING
        target = self._phase_to_state()
        if self.state_machine.can_transit(target):
            self.state_machine.transit(target, reason="收到用户任务")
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
            self._autosave()
        # 本轮结束回到 IDLE（历史保留，供可观测面板查看流转）
        if self.state_machine.can_transit(AgentState.IDLE):
            self.state_machine.transit(AgentState.IDLE, reason="本轮任务结束")
        self.events.emit(Event(EventType.TURN_END, {}))
        self._maybe_synthesize_profile()
        # 纠正指令只在本轮内有效：残留会泄漏进下一条用户消息的全新上下文（v2.14 修复）
        self._pending_correction = None
        # 链路收尾通知：_chat_loop 的 finally 已清零 → 此处 status 为 None，
        # 前端据此收起状态徽章（链路结束直接消失）；自由模式（本轮回无链路）零调用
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
    ) -> "_StepResult":
        """一个 step = 纠正 claim + 一次 LLM 请求 + assistant 落历史 + 工具执行（若有）。

        对齐 dsh 的 step 语义（1 次请求 + 其工具）；收尾 / reflect / 回滚 / 调试重试
        等策略留在 _chat_loop——循环只做编排，不混机制。
        流式中断（cancel_event 置位）：partial 文本不落历史，返回空结果，
        由 _chat_loop 的轮次边界检查收尾。
        """
        # veto 前置纠正：上一步被 doom-loop 拦截时，本次请求前先注入 system 纠正
        if self._pending_correction:
            self._inject_correction(self._pending_correction)
            self._pending_correction = None
        # pre-step hooks：扩展点（返回纠正文本则注入，异常不阻断主循环）。
        # 快照迭代：热插拔 API 不加锁，迭代期增删会抛 RuntimeError，list() 快照规避。
        corrections: list[str] = []
        for hook_name, hook in list(self._step_hooks_pre.items()):
            try:
                correction = hook(turn_idx)
                if correction:
                    corrections.append(correction)
            except Exception:  # noqa: BLE001 — 单个 hook 异常不阻断执行
                self.logger.warning("pre-step hook 异常（%s）", hook_name)
        if corrections:
            self._inject_correction("\n".join(corrections))  # 多条纠正合并为一条，防 system 消息累积
        tool_calls, text, finish_reason = self._stream_turn_recover(on_text, on_reason=on_reasoning, cancel_event=cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            # 流式中断：partial 不落历史（已推送 UI 的部分即最终展示）
            return _StepResult(text="", tool_calls={}, run_failure=None)
        # finish_reason 边界（对齐 OpenCode）：provider 可能在任何 finish 下携带
        # id/name 缺失的截断工具（stop/length/tool_calls 都可能）——统一丢弃不完整
        # 工具：stop 下即终止；其他 finish 下工具集清空后同样按文本终止，
        # 不再为残废工具空转下一轮（曾只在 stop 分支过滤，治一半，2026-08-15 补治）。
        incomplete = [k for k, v in tool_calls.items() if not (v["id"] and v["name"])]
        if incomplete:
            self.logger.warning(
                "丢弃 %d 个不完整 tool_calls（finish_reason=%s）",
                len(incomplete), finish_reason or "无",
            )
            tool_calls = {k: v for k, v in tool_calls.items() if v["id"] and v["name"]}
        self._append_assistant(text, tool_calls)
        if text and text.strip():
            self.tracer.append(TraceEvent(
                ts=time.strftime("%Y-%m-%dT%H:%M:%S"),
                event_type="assistant_msg", surface="chat",
                summary=text[:200].replace("\n", " "),
                detail={"length": len(text), "turn": turn_idx + 1},
            ))
        run_failure: str | None = None
        tool_results: list[str] = []
        if tool_calls:
            before = len(self.messages)
            _, run_failure = self._append_tool_results(
                tool_calls, on_tool=on_tool, on_todo=on_todo, on_tool_start=on_tool_start,
                cancel_event=cancel_event, on_image=on_image,
            )
            # 取本 step 落历史的 tool 消息全文（摘要会被截断，outcome 标记在尾部不能被切掉）
            tool_results = [m["content"] for m in self.messages[before:]
                            if m.get("role") == "tool" and isinstance(m.get("content"), str)]
        return _StepResult(text=text, tool_calls=tool_calls, run_failure=run_failure,
                           finish_reason=finish_reason, tool_results=tool_results)

    @staticmethod
    def _hook_key(fn: Callable[..., Any], name: str | None, target: dict) -> str:
        """hook 身份：显式 name 优先；否则用函数名（bound method 也有 __name__）。

        匿名函数（lambda）的 __name__ 是 "<lambda>"，多个匿名 hook 会互相覆盖——
        此时退化为自动编号 hook-{n}。建议匿名函数显式传 name。
        """
        if name:
            return name
        fn_name = getattr(fn, "__name__", "")
        if fn_name and fn_name != "<lambda>":
            return fn_name
        return f"hook-{len(target)}"

    def add_step_hook(self, when: str, fn: Callable[..., Any], name: str | None = None) -> Callable[[], bool]:
        """注册主循环 hook（P2 扩展点 + 热插拔）。

        when='pre'：每次请求前调用 fn(turn_idx)，返回文本则注入 system 纠正；
        when='post'：每个执行了工具的 step 完成后调用 fn(step_result, turn_idx)
        （纯文本步不触发——策略（reflect/回滚）只需要工具步）。
        name 为可选身份标识——同名重复注册即替换，remove_step_hook(name) 按名卸载。
        内置名（reflect/rollback/audit）受保护：覆盖会与 config.yaml 双通道漂移，直接拒绝。
        返回 disposer（调用即卸载，幂等）——对齐 dsh「register 返回 disposer」惯例，
        是未来作用域自动回卷（组合 disposer）的单元；作用域管理器留待首个真实消费者。
        """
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
        # disposer 只在「键上仍是本 fn」时卸载——同名被替换后旧 disposer 退化为 no-op，防误删新 hook
        return lambda: (target.pop(key, None) is not None) if target.get(key) is fn else False

    def remove_step_hook(self, when: str, name: str) -> bool:
        """运行时卸载 step hook（热插拔）。返回是否存在并已移除。内置名受保护。"""
        if name in _PROTECTED_HOOK_NAMES:
            raise ValueError(f"内置 hook 名称受保护（{name}）——框架拥有，不可热插拔移除")
        if when == "pre":
            return self._step_hooks_pre.pop(name, None) is not None
        if when == "post":
            return self._step_hooks_post.pop(name, None) is not None
        raise ValueError(f"未知 hook 阶段: {when}（可选 pre / post）")

    def add_tool_hook(self, when: str, fn: Callable[..., Any], name: str | None = None) -> Callable[[], bool]:
        """注册工具级 hook（热插拔）：pre 返回非空文本 = veto 阻止执行；post 观察/记录。

        pre 签名 fn(tool_name, arguments) -> str | None；post 签名 fn(tool_name, arguments, result)。
        内置名（reflect/rollback/audit）受保护：覆盖会与 config.yaml 双通道漂移，直接拒绝。
        返回 disposer（调用即卸载，幂等）——与 add_step_hook 同惯例。
        """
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
        # disposer 只在「键上仍是本 fn」时卸载——同名被替换后旧 disposer 退化为 no-op，防误删新 hook
        return lambda: (target.pop(key, None) is not None) if target.get(key) is fn else False

    def remove_tool_hook(self, when: str, name: str) -> bool:
        """运行时卸载工具级 hook（热插拔）。返回是否存在并已移除。内置名受保护。"""
        if name in _PROTECTED_HOOK_NAMES:
            raise ValueError(f"内置 hook 名称受保护（{name}）——框架拥有，不可热插拔移除")
        if when == "pre":
            return self._tool_hooks_pre.pop(name, None) is not None
        if when == "post":
            return self._tool_hooks_post.pop(name, None) is not None
        raise ValueError(f"未知 hook 阶段: {when}（可选 pre / post）")

    def _reflect_hook(self, step: _StepResult, _turn_idx: int) -> None:
        """post hook：执行自检（v3）——execute 阶段每步后内部复盘。"""
        if not (self.reflect_enabled and self.phase == "execute"):
            return
        _stateful_tools = {
            "run", "edit", "write", "quiz_start", "quiz_answer", "memory_save",
        }
        _should_reflect = self.reflect_frequency == "always" or (
            self.reflect_frequency == "milestone"
            and any(tc["name"] in _stateful_tools
                    for tc in step.tool_calls.values() if tc.get("name"))
        )
        if not _should_reflect:
            return
        # 收集本轮工具执行摘要，供自检上下文参考
        _tool_lines: list[str] = []
        for tc in step.tool_calls.values():
            if not tc.get("name"):
                continue
            try:
                args = json.loads(tc["arguments"]) if tc.get("arguments") else {}
            except json.JSONDecodeError:
                args = {}
            # 只保留有价值的关键参数
            _key_args = {k: v for k, v in args.items()
                         if k in ("path", "command", "regex", "pattern", "query")}
            _arg_str = json.dumps(_key_args, ensure_ascii=False) if _key_args else ""
            _tool_lines.append(f"  {tc['name']} {_arg_str}".rstrip())
        _tool_summary = "\n".join(_tool_lines) if _tool_lines else "（上一步无关键操作）"
        self.messages.append({
            "role": "system",
            "content": (
                "[执行自检 — 内部判断，不要对用户输出这段话]\n"
                f"上一步操作:\n{_tool_summary}\n"
                "检查：结果是否达到预期？学生理解程度如何？下一步需要调整吗？\n"
                "→ 一切正常：直接继续，不提\"自检\"二字\n"
                "→ 需要调整：自然地改变策略，不显式说\"我调整了计划\""
            ),
        })

    def _rollback_hook(self, step: _StepResult, _turn_idx: int) -> None:
        """post hook：快照自动回滚（v3）——edit/write 后 run 失败时恢复文件。"""
        if not step.run_failure:
            return
        _rolled_back: list[str] = []
        for tc in step.tool_calls.values():
            if tc.get("name") not in ("edit", "write") or not tc.get("arguments"):
                continue
            try:
                args = json.loads(tc["arguments"]) if tc["arguments"] else {}
            except json.JSONDecodeError:
                continue
            rel = args.get("path", "")
            if not rel:
                continue
            try:
                if self.snapshot.undo_last_edit(rel):
                    _rolled_back.append(rel)
            except Exception:
                pass
        if _rolled_back:
            self.logger.warning("自动回滚 %d 个文件: %s", len(_rolled_back), ", ".join(_rolled_back))
            self.messages.append({
                "role": "system",
                "content": (
                    f"⚠️ run 执行失败，已自动回滚以下文件到修改前状态: "
                    f"{', '.join(_rolled_back)}。请基于原始代码重新分析问题。"
                ),
            })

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
        """工具调用循环（编排层）：多轮 step，最多 max_turns 轮。返回最终文本。

        只做编排：取消检查 / 终止判定 / post hooks 派发 / 策略分支调用；
        机制（请求+工具）在 _step，策略细节（收尾/调试）在 _finalize_* 方法。
        """
        on_tool_cb = on_tool or (lambda _: None)
        # 教学链路（v2）：链路活跃时，主循环每轮按当前 step 加载组件（tools 过滤 + prompt
        # hook），并按 step 声明的信号完成/迁移（complete_on / on_outcome / 超时）；
        # 终步才返回用户。finally 保证任何退出路径都清零链路——组件无残留、无跨轮泄漏。
        # 无链路时本循环与 v2.16 之前逐字等价（自由学习模式零影响）。
        chain_active = self._chain is not None and self._chain.active
        try:
            for turn_idx in range(turn_start, self.max_turns):
                if cancel_event is not None and cancel_event.is_set():
                    self.logger.info("对话已取消（cancel_event 置位），提前终止本轮")
                    return ""
                # 链路超时检查（轮次边界）：flag 由计时器线程置位，迁移只在本线程发生
                if chain_active and self._chain.timeout_pending():
                    timed_out_step = self._chain.consume_timeout()
                    if timed_out_step:
                        moved = self._chain.transition(timeout=True)
                        self._chain_audit_step(timed_out_step, "timeout")
                        self._chain_notify(on_chain)
                        if not moved:
                            return self._chain_final_text()
                        self._inject_correction(
                            f"教学链路提示：环节「{timed_out_step}」时间到，已按链路表进入下一环节。"
                        )
                        continue
                step = self._step(on_text, on_reasoning, on_tool_cb, on_todo, on_tool_start, turn_idx,
                                  cancel_event=cancel_event, on_image=on_image)
                if chain_active:
                    produced = bool(step.text and step.text.strip())
                    if produced:
                        self._chain_text_parts.append(step.text)
                    tools_called = {v["name"] for v in step.tool_calls.values()}
                    if self._chain.completion(produced, tools_called):
                        cur = self._chain.current()
                        cur_id = cur.id if cur else "?"
                        outcome = parse_outcome(step.tool_results) if step.tool_calls else None
                        # delay_s：完成信号满足后停顿 N 秒再迁移（"讲完停 N 秒自动出题"）。
                        # start_delay 内部先取消本步 timeout 计时器并清空其 flag——完成即预算
                        # 使命结束，防止 delay 期间旧计时器置位被下一轮次边界误判为超时。
                        if cur is not None and cur.delay_s is not None:
                            self._chain.start_delay(cur.delay_s)
                            self._chain_notify(on_chain)
                            while not self._chain.delay_pending():
                                if cancel_event is not None and cancel_event.is_set():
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
                    # 纠错循环防护（2026-08-18 监控修复）：连续 N 次纯文本/重复输出后走
                    # on_fail 兜底迁移——不再把 step 超时整段烧在无效纠正上。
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
                                "教学链路提示：多次提示后仍未调用要求的工具，已按链路表兜底规则进入下一环节。"
                            )
                            continue
                        self._inject_correction(
                            f"当前教学环节要求先调用工具「{req}」并等待结果，在此之前不要输出环节总结。"
                            f"本环节工具白名单只有 {', '.join((cur.tools if cur else None) or [req])}——请立即调用它，不要用文本代替。"
                            + ("（注意：你刚才的输出与上一轮完全相同——请立刻改用工具调用，不要重复文本。）"
                               if repeat else "")
                        )
                elif not step.tool_calls:
                    return step.text
                # 剩余轮次不足：执行本次工具后强制收尾，不再接受新的工具调用
                if turn_idx >= self.max_turns - 2:
                    return self._finalize_turn_exhausted(
                        step, turn_idx, on_text, on_tool_cb, on_todo, on_tool_start, on_reasoning, cancel_event,
                    )
                run_failure = step.run_failure

                # post-step hooks（P2 扩展点）：reflect 自检 / 自动回滚等策略挂在此处。
                # 快照迭代：热插拔 API 不加锁，迭代期增删会抛 RuntimeError，list() 快照规避。
                for hook_name, hook in list(self._step_hooks_post.items()):
                    try:
                        hook(step, turn_idx)
                    except Exception:  # noqa: BLE001 — 单个 hook 异常不阻断执行
                        self.logger.warning("post-step hook 异常（%s）", hook_name)

                if run_failure and self.debug_retry_enabled:
                    debug_rounds += 1
                    if debug_rounds >= self.max_debug_rounds:
                        # 达到上限：停止重试，注入结束指令让模型总结现状
                        self.logger.warning("调试已达上限 %d 轮，停止重试", self.max_debug_rounds)
                        return self._finalize_debug_limit(
                            debug_rounds, on_text, on_tool_cb, on_todo, on_tool_start, on_reasoning, cancel_event,
                        )
                    # 换方案重试
                    self._inject_correction(
                        f"上一步运行失败（第 {debug_rounds} 次）。失败信息：{run_failure[:500]}\n"
                        "请分析失败原因，换一种不同的修复方案重试。"
                        f"最多还能尝试 {self.max_debug_rounds - debug_rounds} 轮。"
                    )
                    self.logger.info("run 失败，触发调试重试 %d/%d", debug_rounds, self.max_debug_rounds)
                continue
            msg = "（已达到最大工具轮数，未得到文本响应）"
            on_text(msg)
            return msg
        finally:
            if chain_active and self._chain is not None:
                self.clear_chain()

    def _finalize_turn_exhausted(
        self, step: _StepResult, turn_idx: int,
        on_text: Callable[[str], None],
        on_tool_cb: Callable[[str, str, str, str], None],
        on_todo: Callable[[list[dict]], None] | None,
        on_tool_start: Callable[[str, str, str], None] | None,
        on_reasoning: Callable[[str], None] | None,
        cancel_event: threading.Event | None,
    ) -> str:
        """策略：轮次将尽强制收尾（含额外一轮 LLM 流——故留在循环层方法而非 hook）。"""
        self._inject_correction(
            f"工具轮次即将耗尽（已用 {turn_idx + 1}/{self.max_turns} 轮）。"
            "这是最后的机会，请基于目前掌握的信息，直接输出完整的最终回答，"
            "不要再调用任何工具。给出结论、依据（引用已读到的代码/文档位置）、"
            "以及建议的下一步。"
        )
        self.logger.warning("轮次将尽，强制收尾（第 %d/%d 轮）", turn_idx + 1, self.max_turns)
        final_tool_calls, final_text, _ = self._stream_turn_recover(on_text, on_reason=on_reasoning, cancel_event=cancel_event)
        self._append_assistant(final_text, final_tool_calls)
        # 收尾轮仍请求工具：先执行补全 tool 结果（保持历史完整），再纯文本收尾
        if final_tool_calls:
            self._append_tool_results(final_tool_calls, on_tool=on_tool_cb, on_todo=on_todo, on_tool_start=on_tool_start, cancel_event=cancel_event)
            if cancel_event is not None and cancel_event.is_set():
                # 已取消：不浪费纯文本收尾请求（P3 短路）
                return final_text or step.text
            final_tool_calls, final_text, _ = self._stream_turn_recover(on_text, allow_tools=False, on_reason=on_reasoning, cancel_event=cancel_event)
            self._append_assistant(final_text, final_tool_calls)
            if not final_tool_calls:
                return final_text or step.text
            self.logger.warning("收尾轮仍请求工具，强制以文本兜底")
            return final_text or step.text or "（已达到最大工具轮数，未得到文本响应）"
        # final_tool_calls 为空：文本已在上方 append 落历史（曾重复 append 同一条，2026-08-15 修复）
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
        """策略：调试重试达上限（含总结轮 LLM 流——故留在循环层方法而非 hook）。"""
        self._inject_correction(
            f"调试已重试 {debug_rounds} 次仍失败。"
            "现在必须停止重试。总结：1) 已尝试的方案 2) 失败原因 "
            "3) 建议下一步（可留给学习者手动执行）。"
        )
        final_tool_calls, final_text, _ = self._stream_turn_recover(on_text, on_reason=on_reasoning, cancel_event=cancel_event)
        self._append_assistant(final_text, final_tool_calls)
        if final_tool_calls:
            self._append_tool_results(final_tool_calls, on_tool=on_tool_cb, on_todo=on_todo, on_tool_start=on_tool_start, cancel_event=cancel_event)
            return "（调试已达上限，已请模型总结现状）"
        return final_text

    def save_session(self, title: str = "") -> str:
        """保存当前对话为会话，返回 session_id。"""
        # 提取第一条用户消息作为默认标题
        if not title:
            for m in self.messages:
                if m.get("role") == "user":
                    title = str(m.get("content", ""))[:100]
                    break
        title = title.strip()[:100] or "未命名会话"
        return self._session_mgr.save(
            messages=self.messages,
            style=self.style,
            phase=self.phase,
            title=title,
        )

    def load_session(self, session_id: str) -> bool:
        """加载会话，恢复 messages + phase + style。返回是否成功。

        顺序约定：先切风格（set_style 会清空历史），再加载 messages——
        曾先加载再切风格，跨风格会话被 set_style 清空（已知遗留，2026-08-14 修复）。
        """
        data = self._session_mgr.load(session_id)
        if data is None:
            return False
        loaded_style = data.get("style", "luna")
        if loaded_style in self.valid_styles and loaded_style != self.style:
            self.set_style(loaded_style)  # 风格不同先切（内部清空历史 + 清旧 autosave）
        self.messages = data.get("messages", [])
        self._compaction_summary = ""
        self._compaction_boundary = 0
        self._pruned_tools = set()
        self._pending_correction = None
        # 恢复完整性（v2.14）：phase 校验（非法值会经 _phase_to_state 映射成 EXECUTING 全量暴露）、
        # system prompt 重建（旧阶段块/人格块残留）、状态机同步——对齐 _autorestore 的口径
        phase = data.get("phase", "plan")
        self.phase = phase if phase in ("plan", "execute") else "plan"
        self.system_prompt = self._build_system_prompt()
        self.state_machine = TaskStateMachine(self._phase_to_state())
        self._repair_messages()
        return True

    def stream(self, user_message: str, cancel_event=None, timeout: float | None = None, thread_setup=None):
        """生成器版流式响应，供 Web SSE 使用。
        产出 ('text'|'reason'|'tool'|'tool_start'|'todo'|'ask'|'error', payload)。
        reason：v4 思考模型输出 reasoning_content 时的信号（不携带正文，仅作"思考中"指示）。

        在独立线程中跑 chat()（其回调把事件塞入队列），本生成器按顺序产出。
        cancel_event: threading.Event，置位后停止取事件并终止后台线程（页面刷新时用）。
        timeout: 等待事件的超时秒数；超时产出 ('error', 'timeout')。
        thread_setup: 在 chat() 所在线程启动时执行的初始化回调——
        用于把线程本地变量（如 SSE 队列/事件循环）注入到真正执行工具的线程。
        """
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
                    on_reasoning=lambda _: events.put(("reason", "")),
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
                # 短轮询：让 cancel_event/超时能及时响应，而不是阻塞在 get() 上
                kind, payload = events.get(timeout=0.1)
            except queue.Empty:
                continue
            if kind == "done":
                break
            yield kind, payload
