"""教学装配层（Phase B P4，2026-08-19）——TeachingAgent = engine.AgentCore + 教学插件装配。

引擎主循环/工具执行/流程编排在 engine/agent.py（AgentCore，零教学词）；
本模块负责教学装配：persona/风格、记忆/画像、系统提示构建、阶段语义（plan/execute）、
会话持久化、学习者学情回写、自检/回滚策略 hook——全部经接缝钩子注入引擎。
"""

import json
import os
import re
import threading
import time
from typing import Any, Callable

from .compressor import ContextCompressor
from .config import load_config
from luna_agent.engine.context import agent_root, build_system_prompt, find_project_root
from luna_agent.engine.events import Event, EventType
from luna_agent.engine.messages import content_text
from .learner_store import LearnerStore, migrate_legacy_memory, safe_name
from .memory import MemoryStore
from .memory_v2 import LearnerProfile, TraceEvent, TraceWriter
from .teaching_skill import TeachingSkillStore
from .persona import ManifestError, PersonaManifest, format_persona_block, list_personas, parse_persona
from luna_agent.engine.rag import KnowledgeBase, iter_rag_docs
from luna_agent.engine.safety import SafetyPolicy
from .session import create_session_manager, migrate_legacy_sessions
from luna_agent.engine.snapshot import SnapshotManager
from luna_agent.engine.state import AgentState, TaskStateMachine
from .tools import TodoList, Tool, make_tools  # 组合工厂（通用+教学，P7 正典位置）
from luna_agent.engine.agent import AgentCore, StepResult


# ---------- 会话模式：casual 记忆门控（2026-09-14）----------
#
# 不变量：mode == "casual" 的会话**不得改变 memory/learner/<uid>/ 下任何文件的语义内容**。
# 允许追加 traces/casual/**（L1 不参与任何注入，保留它 = 保留「确实聊过」的可观测性）。
#
# 为什么是「会话属性」而不是「导师属性」：tracer / profile 是用 ADR #19 **用户层目录**
# 构造的（见 __init__），跨导师共享 —— 写库的代码挂在 agent 装配上，与「用哪个导师」无关。
# 所以「把 aurora 改成聊天角色」挡不住污染，换成任何导师都照写。
CASUAL_MODES = ("teaching", "casual")

# ---------- 「教学法」标记：casual 注入时剥离 ----------
#
# prompts/system.md 是**所有导师共享的总纲**，里面混着两类内容：
#   ① 人物底座（身份/口吻/人格纪律/安全红线）—— 闲聊模式也要
#   ② 教学法（教学原则/出题/场景话术/记忆沉淀/阶段流程）—— 闲聊模式不要
# 用标记把 ② 圈出来，casual 注入前剥离；teaching 原样注入。
#
# 标记写进 .md 用 HTML 注释（GitHub 预览时不显示），且**从不进入模型上下文**（剥离后才拼）。
# 等价于「把 system.md 拆成两个文件」，但保住「总纲只有一份、人在一处读全文」。
TEACHING_ONLY_OPEN = "<!-- teaching-only -->"
TEACHING_ONLY_CLOSE = "<!-- /teaching-only -->"
_TEACHING_ONLY_RE = re.compile(
    re.escape(TEACHING_ONLY_OPEN) + r".*?" + re.escape(TEACHING_ONLY_CLOSE),
    re.S,
)


def strip_teaching_only(text: str) -> str:
    """剥离标记内的教学法内容，并折叠因此产生的多余空行。

    宽容策略：**未闭合的 OPEN 标记不删内容**（宁可多注入也不静默丢掉人物底座），
    闭合性由 tests/test_casual_mode.py 对 prompts/*.md 逐个断言 —— 那种配置错误
    该在测试里翻红，不该在运行时猜。
    """
    if not text:
        return text
    out = _TEACHING_ONLY_RE.sub("", text)
    out = re.sub(r"[ \t]+\n", "\n", out)      # 行尾残留空白
    out = re.sub(r"\n{3,}", "\n\n", out)       # 折叠空行
    return out


_MARKER_ALT = re.escape(TEACHING_ONLY_OPEN) + "|" + re.escape(TEACHING_ONLY_CLOSE)
_MARKER_RE = re.compile(_MARKER_ALT)
_MARKER_LINE_RE = re.compile(r"^[ \t]*(?:" + _MARKER_ALT + r")[ \t]*\r?\n", re.M)


def clear_teaching_only_markers(text: str) -> str:
    """只去掉标记、**保留**标记内的内容（teaching 模式用）。

    标记是给人读的结构信息，绝不能进模型上下文 —— 否则 prompt 里混进 HTML 注释，
    既白占 token，又可能被模型当成一条指令去解读（实测漏过一次：teaching 的
    system prompt 里赫然带着 `<!-- teaching-only -->`）。
    """
    if not text:
        return text
    out = _MARKER_LINE_RE.sub("", text)   # 独占一行的标记：整行删掉
    out = _MARKER_RE.sub("", out)         # 行内标记（红线的半句）：只删注释本身
    return re.sub(r"\n{3,}", "\n\n", out)


def render_prompt_for_mode(text: str, mode: str) -> str:
    """按会话模式渲染 prompt 素材 —— 两条路径都**不许**把标记漏进上下文。

    casual：摘掉教学法（连同标记）。teaching：原样保留教学法，只去掉标记。
    """
    if mode == "casual":
        return strip_teaching_only(text)
    return clear_teaching_only_markers(text)


def teaching_only_markers_balanced(text: str) -> bool:
    """标记成对（供测试对 prompts/*.md 断言）。"""
    return text.count(TEACHING_ONLY_OPEN) == text.count(TEACHING_ONLY_CLOSE)

# ── casual 剔除集 = ①「会写学习库」+ ②「出题 / 提问考察」─────────────────────────
# 分两个集合的理由：① 可由 AST 从 handler 源码反推（所以能双向锁死）；
# ② 是**语义分类**、推不出来（出题工具并不写学习库），只能手工维护。
# 过滤只读 CASUAL_DENIED_TOOLS（并集）—— 别在两处各写一遍。

# ① 会写学习库的工具。锚点：tests/test_casual_mode.py 用 AST 反推
# 「handler 真的会写 learner_store / skill_store / memory_store 的工具」，
# 与本集合做**双向相等**断言 —— 新增写库工具忘了登记会翻红，登记了不写库的也翻红。
CASUAL_WRITE_TOOLS = frozenset({
    "memory_save",          # → memory/<style>/learner/<uid>/（L2）与 wrong/<topic>.md
    "teaching_skill_save",  # → teaching-skills.json（最容易顺手沉淀的那个）
    "quiz_start",           # → quiz-session.json
    "quiz_answer",          # → quiz-session.json
    "quiz_review",          # → quiz-review-state.json
    "learning_path",        # → learning-path.json
})

# ② 出题 / 提问考察类工具（2026-09-14 补，用户选「全关」且要硬保证）。
# 它们**不写学习库**，所以进不了 ① 的 AST 锁；但「casual 不出题、不考察」若只靠
# _mode_prompt 的软声明，模型不遵守时没有任何结构拦得住 —— 而界面承诺的是「不考你」。
# 故在工具层做硬保证，让承诺与实现对齐。
#   ⚠ 教训：首版只盯「写库」这一个维度，起草时只想到 math_problem / code_quiz，
#     漏了 chinese_quiz / english_quiz —— 对语文/英语就仍是**错误承诺**，
#     与要修的 bug 同类。现已加 test_quiz_named_tools_are_all_gated 命名启发式兜底。
CASUAL_TEACHING_TOOLS = frozenset({
    "math_problem",    # 出数学题
    "code_quiz",       # 出编程题
    "chinese_quiz",    # 出语文题
    "english_quiz",    # 出英语题
    "ask_user",        # 弹选项卡 —— 是「提问考察」的载体
})

# 实际剔除集 = 两者并集（过滤只看这一个）。
CASUAL_DENIED_TOOLS = CASUAL_WRITE_TOOLS | CASUAL_TEACHING_TOOLS

# casual 下保留的工具：只读工具 + 不碰用户层的执行面（render 落 data/generated/）。
# 此集合与 CASUAL_DENIED_TOOLS 的并集必须**恰好等于**全部工具名（tests 守）——
# 于是「新增一个工具」会强制一次表态，而不是静默沿用旧分类。
# 保留 math_calc / math_verify / chinese_verify / english_verify：它们是**算/判**
# 而不是**出题**，闲聊里「我算得对吗」属正常对话，如实回答并不掉回教学流程。
CASUAL_ALLOWED_TOOLS = frozenset({
    "read", "grep", "list", "run", "edit", "write",
    "rag_search", "memory_search", "todo_write", "read_upload", "render",
    "math_calc", "math_verify",
    "chinese_verify", "english_verify",
    "code_run",
})


class TeachingAgent(AgentCore):
    """教学智能体：AgentCore 主循环 + 教学领域装配（导师人格/学情/阶段/会话）。"""

    # 会话模式与 L1/L3 开关的**类级默认**。
    # 本仓库有既定的「最小存根」测试手法：`TeachingAgent.__new__(TeachingAgent)` 跳过
    # __init__，只手工设置被测路径需要的属性（见 tests/test_audit.py / test_loop_guard.py
    # / test_render.py）。类级默认让这些存根在读到新属性时不炸，且语义与「默认
    # teaching、开关全开」完全一致 —— 比逐个 getattr 兜底更诚实：默认值是声明出来的，
    # 不是散在读取点上的隐式兜底。__init__ 里赋的同名实例属性会正常覆盖它们。
    mode: str = "teaching"
    traces_enabled: bool = True
    traces_keep_days: int = 7
    profile_enabled: bool = True
    profile_threshold: int = 20

    def __init__(
        self,
        llm=None,
        project_root: str | None = None,
        config_path: str | None = None,
        interactive_confirm: bool | None = None,
        confirm_callback: Callable[[str, dict[str, Any]], bool | str] | None = None,
        ask_callback: Callable[[str, list[str], bool, bool], dict] | None = None,
        phase: str = "plan",
        mode: str = "teaching",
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
        from luna_agent.engine.llm import LLMClient

        self.user_id = user_id

        cfg = self.config
        llm = llm or LLMClient()
        # 上下文压缩上限：0/未配置时按模型上下文窗口自动推导（1 token ≈ 1.2 字符，
        # 再留 20% 余量给输出与 system prompt）。1M 上下文的模型不应在 1.6 万字符就压缩。
        configured_chars = int(cfg.get("agent").get("max_history_chars", 0) or 0)
        if configured_chars > 0:
            max_history_chars = configured_chars
        else:
            ctx_tokens = cfg.get("llm").get("context_tokens") or llm.config.resolve_route().context_tokens
            max_history_chars = int(int(ctx_tokens) * 1.2 * 0.8)

        compression_cfg = cfg.get("context").get("compression").to_dict()
        meter_cfg = cfg.get("meter").to_dict()
        audit_cfg = cfg.get("audit").to_dict()
        log_cfg = cfg.get("logging").to_dict()

        super().__init__(
            llm=llm,
            agent_root=self.agent_root,
            user_id=user_id,
            max_turns=int(cfg.get("agent").get("max_turns", 6)),
            max_debug_rounds=int(cfg.get("agent").get("max_debug_rounds", 3)),
            debug_retry_enabled=bool(cfg.get("agent").get("debug_retry", True)),
            doom_loop_threshold=int(cfg.get("agent").get("doom_loop_threshold", 3)),
            max_history_chars=max_history_chars,
            compression_enabled=bool(compression_cfg.get("enabled", True)),
            compression_keep_recent=int(compression_cfg.get("keep_recent", 6)),
            tools_enabled=tools_enabled,
            meter_db=meter_cfg.get("db", "meter.db"),
            meter_enabled=bool(meter_cfg.get("enabled", True)),
            audit_db=audit_cfg.get("db", "meter.db"),
            audit_enabled=bool(audit_cfg.get("enabled", True)),
            audit_keep_days=int(audit_cfg.get("keep_days", 30)),
            log_dir=log_cfg.get("dir", "logs"),
            log_file=log_cfg.get("file", "luna_agent.log"),
            log_level=log_cfg.get("level", "INFO"),
            log_enabled=bool(log_cfg.get("enabled", True)),
        )
        # aux 模型路由（v2.26 对2）：压缩等后台任务可用弱模型（配置 context.compression.aux_model）
        _aux_model = self.config.get("context").get("compression").get("aux_model") or None
        self._compressor = (
            ContextCompressor(self.llm, aux_model=_aux_model) if self.compression_enabled else None
        )

        self.interactive_confirm = (
            interactive_confirm
            if interactive_confirm is not None
            else bool(cfg.get("permissions").get("interactive_confirm", False))
        )
        self._confirm_callback = confirm_callback or self._default_confirm
        self._ask_callback = ask_callback or self._default_ask

        # 会话持久化（v2.4）：保存/恢复完整教学对话；后端可切换（file 默认 / sqlite 多实例）
        session_cfg = cfg.get("session").to_dict()
        self._session_mgr = create_session_manager(
            self.agent_root,
            backend=str(session_cfg.get("backend", "file")),
            max_per_style=int(session_cfg.get("max_per_style", 20)),
            user_id=self.user_id,
        )
        migrate_legacy_sessions(self.agent_root)

        # 快照 / 记忆 / RAG —— 运行时数据固定落在智能体包根，随包移动
        snap_cfg = cfg.get("snapshot").to_dict()
        mem_cfg = cfg.get("memory").to_dict()
        rag_cfg = cfg.get("rag").to_dict()
        self.snapshot = SnapshotManager(
            self.agent_root,
            snapshot_dir=snap_cfg.get("dir", "snapshots"),
            max_keep=int(snap_cfg.get("max_keep", 50)),
            watch_root=self.project_root,
        )
        self.style = "luna"
        # 人格注册表：以 prompts/personas/ 目录扫描为单一真相。
        # 注：prompts/styles.md 是**已废弃的历史文件**，代码从不读取它。人格缺失时的真实兜底
        # 是 system.md（6 导师总表 + 人格纪律 + 教学原则），_load_style 只补一行标题（2026-09-14 澄清）。
        self._persona_registry, persona_errors = list_personas(os.path.join(self.agent_root, "prompts"))
        self._missing_persona_warned: set[str] = set()
        self.valid_styles = set(self._persona_registry) or {"luna"}
        if style in self.valid_styles:
            self.style = style
        elif self.style not in self.valid_styles:
            # 注册表非空但官方 luna 被移除时回退首个可用导师
            self.style = sorted(self.valid_styles)[0]
        self.memory = MemoryStore(
            self.agent_root,
            memory_dir=mem_cfg.get("dir", "memory"),
            max_hits=int(mem_cfg.get("max_hits", 3)),
            namespace=self.style,
            user_id=self.user_id,
        )
        # 双层存储（ADR #19）：用户层学情（画像/错题/学习路径/追踪）跨导师共享
        migrate_legacy_memory(self.agent_root)
        self.learner = LearnerStore(self.agent_root, user_id=self.user_id)
        user_learner_dir = os.path.join(self.agent_root, "memory", "learner", safe_name(self.user_id))
        self.tracer = TraceWriter(user_learner_dir, user_id=self.user_id)
        self.profile = LearnerProfile(user_learner_dir, user_id=self.user_id)
        # L4 教学技能层（v2.26 吸收 hermes 对1）：教法有效性技能卡，会话开始经画像旁路注入
        self.skill_store = TeachingSkillStore(user_learner_dir)
        for err in persona_errors:
            self.logger.warning("Persona manifest 问题: %s", err)

        # RAG 知识库（懒加载：模型在首次检索时才加载）
        rag_dir_path = os.path.join(self.agent_root, rag_cfg.get("dir", "RAG"))
        # 必须递归判定：教材按「科目/册/单元」分子目录时，只扫顶层会把 RAG 整体判为「无文档」
        # 而直接不装配 KnowledgeBase —— 工具与 prompt 段一并消失（2026-09-14 修）
        has_rag_docs = bool(iter_rag_docs(rag_dir_path))
        self.rag = None
        if bool(rag_cfg.get("enabled", True)) and has_rag_docs:
            # 本地模型目录（如 weights/bge-small-zh-v1.5）按 agent_root 解析，兼容任意 CWD；
            # 非本地路径（HF repo id，如 BAAI/...）保持不变走 HF 缓存
            model_name = rag_cfg.get("model", "BAAI/bge-small-zh-v1.5")
            local_model = os.path.join(self.agent_root, model_name)
            if os.path.isdir(local_model):
                model_name = local_model
            self.rag = KnowledgeBase(
                self.agent_root,
                rag_dir=rag_cfg.get("dir", "RAG"),
                model_name=model_name,
                top_k=int(rag_cfg.get("top_k", 4)),
                chunk_max=int(rag_cfg.get("chunk_max", 1200)),
                chunk_overlap=int(rag_cfg.get("chunk_overlap", 100)),
            )

        # 执行反思（v3）：execute 阶段工具调用后自检，动态调整教学策略
        reflect_cfg = cfg.get("reflect").to_dict()
        self.reflect_enabled = bool(reflect_cfg.get("enabled", True))
        self.reflect_frequency = reflect_cfg.get("frequency", "milestone")
        # 露3 主动反思（v2.26 吸收 hermes）：N 轮教学结束注入沉淀 nudge 的轮次计数
        self._turns_since_reflect = 0

        # L1/L3 开关接线（2026-09-14）：traces.enabled / profile.enabled / profile.threshold
        # 此前**声明了但全仓项目代码零读取**（静默真值：关掉毫无效果）。此处接上消费点。
        traces_cfg = cfg.get("traces").to_dict()
        profile_cfg = cfg.get("profile").to_dict()
        self.traces_enabled = bool(traces_cfg.get("enabled", True))
        self.traces_keep_days = int(traces_cfg.get("keep_days", 7) or 7)
        self.profile_enabled = bool(profile_cfg.get("enabled", True))
        # 不写 `or 20`：threshold=0 是合法值（每轮都综合），不该被静默改成 20
        _threshold = profile_cfg.get("threshold", 20)
        self.profile_threshold = 20 if _threshold is None else max(0, int(_threshold))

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
            # run 子进程内存上限（MB，0=关闭）：Windows Job Object 防瞬时大分配 OOM（v2.29）
            run_memory_mb=int(perm.get("run_memory_mb", 1536) or 0),
            # L2 审批永久白名单（v2.27 吸收 hermes）：data/ 受保护且 gitignore——
            # agent 工具改不了它，always 作用域只可能来自用户审批
            approve_whitelist_path=os.path.join(self.agent_root, "data", "approved_families.yaml"),
            # render 绘图代码上限（v2.27）：config render.max_code_chars（0=默认 4000）
            render_max_code_chars=int(cfg.get("render").get("max_code_chars", 0) or 0),
            english_grades=cfg.get("english").get("grades").to_dict(),
            uploads_dir=os.path.join(self.agent_root, str(cfg.get("upload").get("dir", "data/uploads"))),
            learner_store=self.learner,
            clarify=self.request_clarification,
            skill_store=self.skill_store,
        )
        self.tool_map: dict[str, Tool] = {t.name: t for t in self._all_tools}
        self._rag_enabled = bool(rag_enabled) and self.rag is not None
        self.phase = phase if phase in ("plan", "execute") else "plan"
        # 会话模式（casual 记忆门控）。非法值**直接报错**，不学 phase 的静默回退：
        # 静默回退会把「以为在闲聊」变成「正在写学习库」，而防这个正是本模式唯一的理由。
        if mode not in CASUAL_MODES:
            raise ValueError(f"未知会话模式: {mode}（可选 {' / '.join(CASUAL_MODES)}）")
        self.mode = mode
        # prompt 素材文件缓存：key=路径，value=(mtime, content)，mtime 变化自动失效
        self._prompt_file_cache: dict[str, tuple[float, str]] = {}
        self.system_prompt = self._build_system_prompt()
        # 显式任务状态机（就业向：多步骤任务状态管理）
        self.state_machine = TaskStateMachine(self._phase_to_state())
        # 策略 post hooks（reflect 自检 / rollback 回滚）——框架保留名，走装配层特权入口
        self.install_builtin_hook("post", "reflect", self._reflect_hook)
        self.install_builtin_hook("post", "rollback", self._rollback_hook)
        # 会话自动保存/恢复（v2.5）：每轮对话落盘滚动会话，重启后恢复上下文
        self.autosave_enabled = bool(session_cfg.get("autosave", True))
        if self.autosave_enabled and not fresh:
            self._autorestore()

    # ---------- 引擎接缝实现 ----------

    @property
    def tools(self) -> list[Tool]:
        """当前暴露的工具集。工具调用关闭时为空；规划阶段只读，执行阶段全部；RAG 关闭时隐藏 rag_search。"""
        if not self._tools_enabled:
            return []
        if self.phase == "execute":
            base = list(self._all_tools)
        else:
            base = [t for t in self._all_tools if t.readonly]
        # L4 可用性门控（v2.27 吸收 hermes check_fn）：依赖未装配的工具从 schema 隐藏
        # （零 schema 占用，模型不会拿到必失败的调用面）
        base = [t for t in base if t.is_available()]
        if not self._rag_enabled:
            base = [t for t in base if t.name != "rag_search"]
        manifest = self._persona_manifest(self.style)
        if manifest is not None and manifest.tools:
            # 工具白名单：manifest 声明 tools 时叠加过滤（阶段只读规则仍未覆盖到的那部分）
            allowed = set(manifest.tools)
            base = [t for t in base if t.name in allowed]
        if self._chain is not None and self._chain.active:
            # 教学链路（v2.16）：当前 step 的工具白名单再叠加过滤——
            # 数据驱动的「已有工具可见性」，非动态建工具（与三槽 ADR 的边界）
            step_tools = self._chain.current_tools()
            if step_tools is not None:
                base = [t for t in base if t.name in step_tools]
        if self.mode == "casual":
            # 记忆门控 G3：casual 不暴露任何写学习库的工具。
            # 放在最后一道 —— 前面还有阶段只读 / manifest 白名单 / 链路 step 三道过滤，
            # 任一通道「放行」都不得绕过这道（过滤是交集运算，顺序无关但必须最后兜底）。
            base = [t for t in base if t.name not in CASUAL_DENIED_TOOLS]
        return base

    def _persist_turn(self) -> None:
        self._autosave()

    def _on_turn_start(self) -> None:
        # 进入工作状态：plan 阶段 → PLANNING，execute 阶段 → EXECUTING
        target = self._phase_to_state()
        if self.state_machine.can_transit(target):
            self.state_machine.transit(target, reason="收到用户任务")

    def _on_turn_end(self) -> None:
        # 本轮结束回到 IDLE（历史保留，供可观测面板查看流转）
        if self.state_machine.can_transit(AgentState.IDLE):
            self.state_machine.transit(AgentState.IDLE, reason="本轮任务结束")
        self.events.emit(Event(EventType.TURN_END, {}))
        self._maybe_synthesize_profile()
        # L4 技能卡命中检测（v2.26 对1 接线）：本轮回复引用了注入的教法 → 保活命中计时
        self._hit_skills_from_turn()
        # 露3 主动反思（v2.26 吸收 hermes）：每 N 轮教学结束提示模型自评是否值得沉淀
        self._maybe_reflect_nudge()

    def _maybe_reflect_nudge(self) -> None:
        """N 轮反思钩子（露3）：连续教学 sediment_every_n 轮后注入沉淀自检提示。

        语义对齐 hermes `_on_turn_end` 到期检查：只提示不自写——沉淀与否由模型
        调用 memory_save / teaching_skill_save 决定；近期已沉淀过则免提示（噪音降级）。
        提示注入为 system 消息（与 verify-on-stop 同模式），只影响下一轮 LLM 上下文。

        casual 下整条跳过（门控 G5）：提示正文**明写着**「调用 memory_save 或
        teaching_skill_save」，而 G3 已把这两个工具藏起来了 —— 注入了就是让模型
        去调用看不见的工具（本仓库已知故障模式）。
        """
        interval = int(self.config.get("reflect").get("sediment_every_n", 0) or 0)
        if interval <= 0:
            return
        if self.mode == "casual":
            return
        self._turns_since_reflect += 1
        if self._turns_since_reflect < interval:
            return
        self._turns_since_reflect = 0
        if self._turn_used_sediment_tool():
            return
        # 创作类 turn（用过 render）免 nudge（v2.27）：绘图迭代不打断、不累积噪音
        if self._turn_used_render():
            return
        self._inject_correction(
            "【沉淀反思】已连续教学若干轮。自检本段教学：有没有验证有效、值得沉淀的经验？\n"
            "有 → 调用 memory_save 或 teaching_skill_save 沉淀（教法有效性优先 teaching_skill_save）；"
            "没有 → 忽略本条提示，继续当前教学即可。\n"
            "不要沉淀：环境依赖失败、负面声明、瞬态错误、一次性任务、未解决的失败。"
        )
        self.logger.info("反射 nudge：连续 %d 轮到期，注入沉淀自检提示", interval)

    def _turn_used_sediment_tool(self) -> bool:
        """最近几轮内是否已调用沉淀工具（memory_save / teaching_skill_save）。"""
        for m in self.messages[-8:]:
            if m.get("role") != "assistant":
                continue
            for tc in m.get("tool_calls", []) or []:
                name = tc.get("function", {}).get("name", "")
                if name in ("memory_save", "teaching_skill_save"):
                    return True
        return False

    def _turn_used_render(self) -> bool:
        """最近一轮是否用过 render（绘图/创作类 turn——免反思 nudge 打断）。"""
        for m in reversed(self.messages):
            if m.get("role") != "assistant":
                continue
            for tc in m.get("tool_calls", []) or []:
                if tc.get("function", {}).get("name") == "render":
                    return True
            return False  # 只检查最近一条 assistant 消息
        return False

    def _hit_skills_from_turn(self) -> None:
        """扫描最近一条 assistant 回复：命中注入技能卡的 topic 或教法片段 → hit_skill。

        卡片量 ≤5、文本量小，直接子串匹配即可：topic 精确出现为主信号，
        approach 任意 ≥6 字连续片段出现为次信号（模型可能改写措辞）。
        """
        if self.mode == "casual":
            return  # 门控 G6：hit_skill 会写 teaching-skills.json（学习库），闲聊不该计命中
        text = ""
        for m in reversed(self.messages):
            if m.get("role") == "assistant" and m.get("content"):
                text = content_text(m["content"])
                break
        if not text:
            return
        for card in self.skill_store.list_active_skills():
            topic = str(card.get("topic", ""))
            approach = str(card.get("approach", "")).strip()
            if topic and topic in text:
                self.skill_store.hit_skill(topic)
            elif len(approach) >= 6 and any(
                approach[i:i + 6] in text for i in range(len(approach) - 5)
            ):
                self.skill_store.hit_skill(topic)

    def _on_context_reset(self) -> None:
        self.state_machine.reset()

    def _on_chain_end(self, log: list[dict[str, Any]]) -> None:
        """流程执行日志回写 learner_store（chain-runs.json，学情画像被驱动）。"""
        if self.mode == "casual":
            return  # 门控 G7：chain-runs.json 属学习库
        self.learner.append_chain_run({
            "chain_id": self._chain.chain.id,
            "chain_name": self._chain.chain.name,
            "started_at": log[0].get("started_at"),
            "steps": log,
        })

    def _on_confirm_enter(self, name: str) -> None:
        if self.state_machine.can_transit(AgentState.PENDING_CONFIRM):
            self.state_machine.transit(AgentState.PENDING_CONFIRM, reason=f"工具 {name} 待确认")

    def _on_confirm_exit(self, name: str) -> None:
        target = self._phase_to_state()
        if self.state_machine.can_transit(target):
            self.state_machine.transit(target, reason=f"工具 {name} 确认完成")

    def _trace_surface(self, surface: str) -> str:
        """事件表面归类；casual 会话一律打 "casual"（门控 G4）。

        "casual" **不在** `memory_v2.SYNTHESIS_SURFACES` 里 —— 画像合成的读取面天然
        覆盖不到它。这是 G2 的结构性一半；另一半是 `_synthesize_profile` 里的显式过滤
        （防跨模式串味：casual 聊完切回 teaching，teaching 那轮照样会捞到那批事件）。
        """
        return "casual" if self.mode == "casual" else (surface or "chat")

    def _trace_event(self, event_type: str, summary: str, detail: dict[str, Any] | None = None, surface: str = "") -> None:
        if not self.traces_enabled:
            return  # config traces.enabled（2026-09-14 接线：此前关不掉，属静默真值）
        try:
            self.tracer.append(TraceEvent(
                ts=time.strftime("%Y-%m-%dT%H:%M:%S"),
                event_type=event_type, surface=self._trace_surface(surface),
                summary=summary,
                detail=detail or {},
            ))
        except OSError as e:
            # 磁盘写失败（满/权限）降级为日志，不中断对话（审核 P2：唯一裸奔的持久化路径）
            self.logger.warning("L1 事件追踪落盘失败（%s）: %s", event_type, e)

    def _phase_denied_message(self, name: str) -> str:
        return f"工具 {name} 当前不可用（阶段: {self.phase}）。请改用当前可用的工具或切换阶段。"

    def _tool_surface(self, name: str) -> str:
        if name in ("read", "grep", "list", "run", "edit", "write"):
            return "code"
        if name.startswith("memory_"):
            return "memory"
        if name.startswith("quiz_"):
            return "quiz"
        return "chat"

    # ---------- 状态 / 阶段 ----------

    @property
    def state(self) -> str:
        """当前工作流状态（idle/planning/pending_confirm/executing/rollback）。"""
        return self.state_machine.value

    def _phase_to_state(self) -> AgentState:
        """当前阶段对应的工作态：plan → PLANNING，execute → EXECUTING。"""
        return AgentState.PLANNING if self.phase == "plan" else AgentState.EXECUTING

    @property
    def tools_enabled(self) -> bool:
        return self._tools_enabled

    def enable_tools(self, enabled: bool) -> bool:
        """运行时开关工具调用：关闭后 LLM 以纯文本模式回答，适合纯聊天场景。"""
        self._tools_enabled = bool(enabled)
        if not self._tools_enabled:
            if self.state_machine.can_transit(AgentState.IDLE):
                self.state_machine.transit(AgentState.IDLE, reason="工具调用关闭")
        else:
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
            return False
        self._rag_enabled = bool(enabled)
        self.system_prompt = self._build_system_prompt()
        if enabled and self.rag is not None:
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
        if self._tools_enabled:
            target = AgentState.PLANNING if phase == "plan" else AgentState.EXECUTING
            if self.state_machine.can_transit(target):
                self.state_machine.transit(target, reason=f"阶段切换 → {phase}")
        # 经 _trace_event 统一落盘（2026-09-14）：原先直写 tracer，绕过了 traces.enabled
        # 与 casual 表面映射 —— 同一类「写库点各自为政」的隐患
        self._trace_event("phase_change", f"阶段切换 → {phase}",
                          detail={"from": old_phase, "to": phase})
        self.events.emit(Event(EventType.PHASE_CHANGE, {"from": old_phase, "to": phase}))
        self.logger.info("阶段切换 → %s（状态 %s）", phase, self.state)

    def set_mode(self, mode: str) -> None:
        """切换会话模式（teaching / casual）—— 记忆门控的总开关。

        casual：不写学习库（画像 / 错题 / 测验 / 学习路径 / 教法卡 / 链路记录），
        事件只落 `traces/casual/`。**不给模型 set_mode 工具**："这轮算不算学习"不该由
        模型自己判定 —— 那正是要防的东西。
        """
        if mode not in CASUAL_MODES:
            raise ValueError(f"未知会话模式: {mode}（可选 {' / '.join(CASUAL_MODES)}）")
        if mode == self.mode:
            return
        old_mode = self.mode
        self.mode = mode
        # 切到 casual 时自动卸载教学链路（2026-09-14）。理由不是"整洁"，是**故障**：
        # 链路环节的白名单来自 step.tools，而 review-srs 的 s1 白名单就是 quiz_review ——
        # 该工具在 casual 被剔除 ⇒ 环节可见工具归零，同时注入的环节指令还在说
        # 「本环节仅可用 quiz_review，其他调用会被拒绝」→ 模型被要求调用一个已被拒绝的工具。
        # 与 set_style 切导师时的 clear_chain() 同路数（链路本就绑定单次流程，不属于闲聊）。
        if mode == "casual":
            self.clear_chain()
        self.system_prompt = self._build_system_prompt()
        self._trace_event("mode_change", f"会话模式切换 → {mode}",
                          detail={"from": old_mode, "to": mode})
        self.events.emit(Event(EventType.MODE_CHANGE, {"from": old_mode, "to": mode}))
        self.logger.info("会话模式切换 → %s（学习库写入 %s）",
                         mode, "关闭" if mode == "casual" else "开启")

    def set_style(self, style: str) -> None:
        """切换教学性格（personas 注册的导师 id），重建 system prompt。

        切换会重置对话历史：模型对旧性格的自述有强惯性，仅更新 system prompt 不足以覆盖；
        重置历史保证新性格立即生效。底层铁律（只读/权限/严谨性）由系统 prompt 固定。
        """
        if style not in self.valid_styles:
            raise ValueError(f"未知教学人格: {style}（已注册: {' / '.join(sorted(self.valid_styles))}）")
        if style == self.style:
            return
        old_style = self.style
        self.style = style
        self.clear_chain()  # 链路绑定单次 chat()：切人格即卸载残留链路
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
        self._trace_event("style_change", f"切换教学人格 → {style}",
                          detail={"from": old_style, "to": style})
        self.events.emit(Event(EventType.STYLE_CHANGE, {"from": old_style, "to": style}))
        self.logger.info("教学性格切换 → %s（重置会话历史，切换记忆库）", style)

    def _reset_context_state(self) -> None:
        """对话上下文状态的统一清理（切导师与手动重置共用）。"""
        self.messages = []
        self._compaction_summary = ""
        self._compaction_boundary = 0
        self._pruned_tools = set()
        self._tool_call_history.clear()
        self._pending_correction = None
        self._turns_since_reflect = 0
        self._on_context_reset()

    def reset(self) -> None:
        self.clear_chain()  # 链路绑定单次 chat()：重置对话即卸载残留链路
        self._reset_context_state()
        if self.autosave_enabled:
            try:
                self._session_mgr.clear_autosave(self.style)
            except OSError:
                pass
        self.logger.info("会话已重置（自动保存已清除）")

    # ---------- 人格 / 系统提示 ----------

    def _persona_manifest(self, style: str) -> PersonaManifest | None:
        """当前人格 manifest。优先注册表，回退直接读 prompts/personas/{style}.md。"""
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
            self.logger.warning(
                "Persona manifest 无效，该导师的人格段退化为仅标题（神话口吻失效，system.md 通用人格仍生效）: %s",
                e,
            )
            return None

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
        nxt = text.find("\n## ", start + 3)
        section = text[start:nxt if nxt > 0 else len(text)]
        # phases.md 走的是本属性，**不经过 _load_persona** —— 渲染必须在这里也做一次。
        # 漏了它的后果实测过：casual 仍注入「不直接甩答案」「链路例外：quiz 必须用
        # ask_user」以及「可用工具：…memory_save…」；teaching 则会把标记本身注入。
        section = render_prompt_for_mode(section, self.mode)
        return f"\n\n# 当前阶段：{self.phase}\n{section.strip()}"

    def _read_prompt_file(self, path: str) -> str:
        """带 mtime 缓存的 prompt 素材读取：文件未变则返回缓存内容。"""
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

    def _mode_prompt(self) -> str:
        """casual 模式的契约段 —— **覆盖**总纲里的教学法（门控 G5 的另一半）。

        为什么必须是「覆盖式」而不是「补一句」：总纲的 §教学原则（Socratic 先提问）、
        §教学互动（必须用 ask_user 出题）、§红线（闲聊适度、主线围绕学习主题）
        **排在前面且语气强硬**，只补一句软声明压不住（2026-09-14 实测：
        casual 的 system prompt 里 18552→5615 字符只砍掉了技能 md，教学法整段都在，
        用户观察到「闲聊时导师还是提问」就是这个原因）。

        所以现在是两层：**结构层**用 strip_teaching_only 摘掉总纲的教学法段，
        **声明层**用本段明确"本模式不做教学法"，两者互为兜底。
        """
        if self.mode != "casual":
            return ""
        return (
            "\n\n# 当前模式：闲聊\n\n"
            "本轮是**闲聊模式**：不产生任何学习记录，也没有教学工具可用。"
            "**写库类**（memory_save / teaching_skill_save / quiz_* / learning_path）"
            "与**出题类**（math_problem / code_quiz / chinese_quiz / english_quiz / ask_user）"
            "都已从你的工具列表移除 —— 你看不到它们，也不要假装调用、更不要假装已经记录。\n\n"
            "**本模式不做教学法**（下述覆盖任何教学类规则）：\n"
            "- 不主动提问考察、不出题、不弹选择题、不布置「下一步」——学生想聊什么就聊什么；\n"
            "- 不把话题往学习上带，也不要求学生「先说说你的理解」；\n"
            "- 不提出「记录下来」「存进错题本」「来做个测验」，也不要假装已经记录；\n"
            "- 学生**主动**问知识问题仍如实、准确地回答，只是不进入教学流程。\n\n"
            "仍然生效：当前人格与口吻、用中文回答（术语首次出现可附英文原名）、不编造、"
            "以及阶段对工具的限制（规划=只读、执行=可写，以工具列表为准）。\n"
            "若学生想开始学习，提醒他切到「学习模式」。"
        )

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
        # L4 教学技能卡（teaching-skills.json → 「已验证有效的教法」）也是教学法，
        # casual 不注入。G5 原先只 gate 了 _load_skills（prompts/skills/*.md），
        # **没覆盖这里** —— 两条来源不同，漏一条就会照旧注入。
        skills_block = "" if self.mode == "casual" else self.skill_store.render_skills_block()
        if skills_block:
            skills_block = "\n\n" + skills_block
        # 会话模式段与阶段段相邻（两者都是「当前会话状态」的性质，不是导师人格）
        mode_block = self._mode_prompt()
        return build_system_prompt(
            self.project_root,
            identity=persona,
            extra_skills=(skills + style_block + memory_block + rag_block + profile_block
                          + skills_block + mode_block + self.phase_prompt),
        )

    def _load_style(self, style: str) -> str:
        manifest = self._persona_manifest(style)
        if manifest is not None:
            # 传**生效**工具集（四层过滤后的 self.tools），不传 manifest 声明的原始清单：
            # 原先直接打印 manifest.tools，casual 下会把 6 个已隐藏的写库工具照旧广告出去
            # （实测「广告 7 个但不可见」），等于提示模型去调用看不见的工具。
            return format_persona_block(manifest, tools=[t.name for t in self.tools])
        # 兜底：人格文件缺失或解析失败。此前是**静默**的——导师变成没有性格的空壳，
        # 而失败原因只体现在 valid_styles 少一项（学生看不到、老师也看不到）。
        # 每个 style 只告警一次，避免逐轮刷屏（漏配应当被发现，不是被容忍）。
        if style not in self._missing_persona_warned:
            self._missing_persona_warned.add(style)
            self.logger.warning(
                "导师 %s 没有可用的人格文件 prompts/personas/%s.md——本轮起只有 system.md 的通用人格，"
                "第一人称与神话设定失效。请检查文件是否存在、frontmatter 是否合法"
                "（一致性由 tests/test_personas.py 守）",
                style,
                style,
            )
        return f"\n\n# 当前人格：{style}"

    def _load_persona(self, path: str | None) -> str:
        """总纲文本；casual 模式下剥离其中的「教学法」段（见 strip_teaching_only）。

        剥离放在这里（而不是 _build_system_prompt）的理由：本方法的名字就是
        「装载总纲」，按会话模式给出该给的正文是它的职责；缓存的原始文本不受影响。
        """
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        target = path or os.path.join(here, "prompts", "system.md")
        return render_prompt_for_mode(self._read_prompt_file(target), self.mode).strip()

    def _load_skills(self, style: str) -> str:
        """按当前导师的绑定技能清单，把对应技能指令注入 system prompt。

        casual 下返回空串（门控 G5）：技能正文要求调用教学工具，而那些工具在
        casual 下不可见（G3）—— 注入技能 = 要求模型调用看不见的工具。
        """
        if self.mode == "casual":
            return ""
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

    # ---------- 默认交互回调（CLI）----------

    def _default_confirm(self, name: str, args: dict[str, Any]) -> bool | str:
        """默认确认回调：CLI 场景用 input() 交互，Web 可注入自己的回调替代。

        L2 审批作用域（v2.27）：返回 True（本次）/ "session"（本会话免确认）/
        "always"（永久白名单，落 data/approved_families.yaml）/ False（拒绝）。
        """
        detail = args.get("command") or args.get("path") or json.dumps(args, ensure_ascii=False)
        try:
            resp = input(f"[确认] 执行 {name}: {detail}\n[y=本次 / s=本会话 / a=永久白名单 / N=拒绝] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False
        if resp in ("s", "session"):
            return "session"
        if resp in ("a", "always"):
            return "always"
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

    # ---------- 策略 post hooks（reflect / rollback）----------

    def _reflect_hook(self, step: StepResult, _turn_idx: int) -> None:
        """post hook：执行自检（v3.1）——execute 阶段每步后内部复盘。

        frequency 档位（config reflect.frequency）：
          milestone（默认）— 仅状态变更工具触发（run/edit/write/quiz/memory_save）；
          always         — 每步触发；
          anomaly        — milestone + 工具失败信号（read 错误/安全拦截/审批被拒等
                            debug 闭环管不到的失败）；run 失败经 milestone 通道照常触发
                            （debug 管重试、reflect 管方向，分工互补）；
          never          — 关闭。
        用户主动中断（status=interrupted）有意不触发 anomaly——打断不是需要反思的异常，
        勿当 bug 修掉。
        """
        if not (self.reflect_enabled and self.phase == "execute"):
            return
        _stateful_tools = {
            "run", "edit", "write", "quiz_start", "quiz_answer", "memory_save",
        }
        _milestone = any(tc["name"] in _stateful_tools
                         for tc in step.tool_calls.values() if tc.get("name"))
        # run 失败由 debug 闭环处理重试；run ∈ milestone（成败都反思方向），其他工具失败
        # （read 错误/安全拦截/审批被拒）由 anomaly 补触发——两侧天然互补，无需显式排除
        _anomaly = any(s == "failed" for _, s, _ in (step.tool_statuses or []))
        _should_reflect = (
            self.reflect_frequency == "always"
            or (self.reflect_frequency == "milestone" and _milestone)
            or (self.reflect_frequency == "anomaly" and (_milestone or _anomaly))
        )
        if not _should_reflect:
            return
        _tool_lines: list[str] = []
        # 关键参数白名单（v3.1 扩参：教学工具高频参数——math_calc expression / quiz topic /
        # math_verify answer,expected / code_run code / quiz_answer question 等）；长参数截断防摘要膨胀
        _key_params = ("path", "command", "regex", "pattern", "query",
                       "expression", "topic", "question", "code", "answer", "expected")
        for tc, (_name, _status, snippet) in zip(step.tool_calls.values(), step.tool_statuses or []):
            if not tc.get("name"):
                continue
            try:
                args = json.loads(tc["arguments"]) if tc.get("arguments") else {}
            except json.JSONDecodeError:
                args = {}
            _key_args = {k: v for k, v in args.items() if k in _key_params}
            _arg_str = json.dumps(_key_args, ensure_ascii=False) if _key_args else ""
            if len(_arg_str) > 80:
                _arg_str = _arg_str[:80] + "…"
            line = f"  {tc['name']} {_arg_str}".rstrip()
            # 结果概要（v3.1 anomaly）：失败/异常信号随摘要供模型自检时看到
            # （如「grep 无匹配」「read 文件不存在」「审批被拒」）——不强制触发，只喂给反思；
            # 逐行带自己的 snippet（同名多次调用互不覆盖）
            if snippet:
                line += f" → {snippet}"
            _tool_lines.append(line)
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

    def _rollback_hook(self, step: StepResult, _turn_idx: int) -> None:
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

    # ---------- 会话持久化 ----------

    def _compaction_payload(self) -> dict[str, Any] | None:
        """压缩状态（摘要+边界）落盘载荷；无压缩痕迹时返回 None。"""
        if self._compaction_boundary <= 0 and not self._compaction_summary:
            return None
        return {
            "boundary": self._compaction_boundary,
            "summary": self._compaction_summary,
        }

    def _restore_compaction(self, data: dict[str, Any] | None) -> None:
        """从会话数据恢复压缩状态（校验：summary 截断、boundary 非负；索引钳制在调用方 repair 后）。

        v2.28 修复：压缩状态此前不随会话持久化——恢复/重建（切模型、重启）后
        已压缩的早期历史被重新全额计数（上下文进度条回满 100%，且下轮重复 LLM 压缩）。
        """
        comp = data.get("compaction") if isinstance(data, dict) else None
        summary = ""
        boundary = 0
        if isinstance(comp, dict):
            raw_summary = comp.get("summary")
            raw_boundary = comp.get("boundary")
            if isinstance(raw_summary, str):
                cap = max(self.max_history_chars, 50_000)
                summary = raw_summary[:cap]
            if isinstance(raw_boundary, int) and not isinstance(raw_boundary, bool) and raw_boundary > 0:
                boundary = raw_boundary
        self._compaction_summary = summary
        self._compaction_boundary = boundary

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
                mode=self.mode,
                title=title,
                compaction=self._compaction_payload(),
            )
        except OSError:
            self.logger.debug("自动保存失败（IO 错误），跳过")

    def _autorestore(self) -> None:
        """服务重启后自动恢复最近的自动保存会话（messages + phase + style）。"""
        data = self._session_mgr.load_autosave(self.style)
        if not data:
            data = self._latest_autosave()
        if not data:
            return
        messages = data.get("messages", [])
        if not messages:
            return
        self.messages = messages
        self._restore_compaction(data)
        self._pruned_tools = set()
        phase = data.get("phase", "plan")
        if phase in ("plan", "execute"):
            self.phase = phase
        # 模式随会话恢复：不恢复会让「设成 casual 后重启」静默回到 teaching ——
        # 与「casual 下静默写库」相比方向相反但同样隐蔽。非法/缺失一律回落 teaching。
        saved_mode = data.get("mode", "")
        if saved_mode in CASUAL_MODES:
            self.mode = saved_mode
        saved_style = data.get("style", "")
        if saved_style in self.valid_styles and saved_style != self.style:
            self.style = saved_style
            self.memory.set_namespace(saved_style)
        self.system_prompt = self._build_system_prompt()
        self.state_machine = TaskStateMachine(self._phase_to_state())
        self.messages.append({
            "role": "system",
            "content": (
                "[会话恢复 — 内部提示，不要对用户输出这段话]\n"
                "这是从上次会话恢复的历史记录。其中若包含对自身能力的旧描述"
                "（如「不能删除文件」「没有某某工具」），一律以当前工具清单和系统提示为准，"
                "它们可能已经过时。按用户当前请求实际调用可用工具，需要审批的操作会弹窗确认。"
            ),
        })
        # Turn 恢复接续（v2.23）：历史尾部有中断标记 → 追加接续提示（模型知道"接着干"而非从头来）
        if any(str(m.get("content", "")).startswith("[对话中断]")
               for m in messages[-3:]):
            self.messages.append({
                "role": "system",
                "content": (
                    "[会话接续 — 内部提示，不要对用户输出这段话]\n"
                    "上次对话在中断处结束。请自然接续完成未完成的工作，不要重复已完成的操作；"
                    "如需澄清可直接提问。"
                ),
            })
        self._repair_messages()
        # repair 可能删消息 → 边界越界钳制（多算一两条约等于重计入摘要区，安全保守）
        if self._compaction_boundary > len(self.messages):
            self._compaction_boundary = len(self.messages)
        self._trim_history(allow_llm=False)
        self.logger.info(
            "已自动恢复会话（%s，%d 条消息，阶段 %s，模式 %s，导师 %s）",
            data.get("title", "未命名"), len(messages), self.phase, self.mode, self.style,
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

    def save_session(self, title: str = "") -> str:
        """保存当前对话为会话，返回 session_id。"""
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
            compaction=self._compaction_payload(),
        )

    def load_session(self, session_id: str) -> bool:
        """加载会话，恢复 messages + phase + style。返回是否成功。"""
        data = self._session_mgr.load(session_id)
        if data is None:
            return False
        loaded_style = data.get("style", "luna")
        if loaded_style in self.valid_styles and loaded_style != self.style:
            self.set_style(loaded_style)
        self.messages = data.get("messages", [])
        self._restore_compaction(data)
        self._pruned_tools = set()
        self._pending_correction = None
        phase = data.get("phase", "plan")
        self.phase = phase if phase in ("plan", "execute") else "plan"
        self.system_prompt = self._build_system_prompt()
        self.state_machine = TaskStateMachine(self._phase_to_state())
        self._repair_messages()
        if self._compaction_boundary > len(self.messages):
            self._compaction_boundary = len(self.messages)
        return True

    # ---------- 画像合成（L3）----------

    def _maybe_synthesize_profile(self) -> None:
        """检查是否需要更新 L3 学习者画像，如需则后台线程触发 LLM 综合。

        casual 下直接 return（门控 G1）。**G1 不能替代 G2**：casual 事件一旦落进
        traces/，读取侧的 recent_events 就会捞到它 —— 采集侧挡不住读取侧；更麻烦的是
        跨模式串味（casual 聊完切回 teaching，teaching 那次合成照样总结 casual 事件）。
        所以读取侧还必须显式过滤（见 _synthesize_profile 首行）。
        """
        if self.mode == "casual":
            return
        if not self.profile_enabled:
            return  # config profile.enabled（2026-09-14 接线：此前关不掉）
        event_count = self.tracer.event_count()
        if not self.profile.needs_update(event_count, threshold=self.profile_threshold):
            return
        recent = self.tracer.recent_events(n=30)
        if not recent:
            return
        lock = getattr(self, "_profile_synth_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._profile_synth_lock = lock
        if not lock.acquire(blocking=False):
            return

        def _run() -> None:
            try:
                self._synthesize_profile(recent, event_count)
            finally:
                lock.release()

        threading.Thread(target=_run, daemon=True).start()

    def _synthesize_profile(self, recent: list[dict], event_count: int) -> None:
        # 门控 G2（读取侧，**不能省**）：casual 事件不得进入画像。
        # 专测「跨模式串味」的那条用例走的就是这里 —— 在 casual 聊完切回 teaching，
        # teaching 会话合成时照样会把那批事件捞进来，只在采集侧打标记挡不住。
        recent = [e for e in recent if e.get("surface") != "casual"]
        if not recent:
            return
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

    # ---------- 可观测 ----------

    def usage_summary(self, days: int = 7, all_users: bool = False) -> dict[str, Any]:
        """LLM 流量用量按日聚合（请求数 / token）。"""
        return self._meter.summary(days=days, user_id=None if all_users else self.user_id)

    def usage_today(self, all_users: bool = False) -> dict[str, Any]:
        """今日（自然日）用量聚合——UI「今日Token总量」数据源。"""
        return self._meter.today(user_id=None if all_users else self.user_id)

    def context_usage(self) -> dict[str, Any]:
        """当前上下文占用（发送视图字符数 / 压缩上限 / 百分比），供 UI 计量条展示。"""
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
        """安全审计轨迹查询（最新在前）。"""
        return self._audit.query(
            days=days, limit=limit, event_type=event_type,
            user_id=None if all_users else self.user_id,
        )
