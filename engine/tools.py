"""Function Calling 工具注册与执行（引擎层——领域无关）。

每个工具是 (name, description, parameters_schema, handler)。handler 返回字符串，
agent 主循环将其作为 tool 消息注入上下文。参数校验复用 JSON Schema 基础校验。

本模块提供：
  - 工具框架：Tool / TodoList / 取消信号（set_tool_cancel / tool_cancelled）
  - 通用工具工厂 make_engine_tools：read / grep / list / run / edit / write /
    memory_search / memory_save / todo_write / rag_search（可选）
领域专用工具（出题/判题/交互提问等）在应用层注册（见 teaching/tools.py）。
"""

import json
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from .path_scope import validate_command_paths
from .safety import SafetyPolicy, _cmd_tokens, run_command
from .uploads import is_binary_head

MAX_READ_LINES = 2000
MAX_GREP_MATCHES = 40
MAX_GREP_FILES = 20000  # grep 单次扫描文件数预算（防扫进巨型 vendor 镜像树导致卡死，超限即停）

# 工具可取消（v2.16）：每轮请求的 cancel_event 经 agent._execute_tool 注入线程局部，
# 长耗时工具（grep 的 os.walk 等）周期性检查 tool_cancelled() 实现真正可中断。
_tool_local = threading.local()


class AvailabilityCache:
    """check_fn 结果缓存（v2.27 吸收 hermes L4）：TTL 30s + last-good 60s 宽限。

    - TTL 内直接返回缓存结果（探测有成本：RAG 加载/进程检查，不应每轮 LLM 请求都探）
    - TTL 外探测失败时：若 60s 内有 last-good，仍按可用——一次瞬态失败不剥掉整个工具集
      （对齐 hermes tools/registry.py 的 TTL/last-good 语义；工具级「横跳」比「偶尔不可见」糟）
    """

    def __init__(self, ttl: float = 30.0, grace: float = 60.0):
        self._ttl = ttl
        self._grace = grace
        self._cache: dict[str, tuple[float, bool]] = {}  # key -> (checked_at, ok)
        self._last_good: dict[str, float] = {}  # key -> 最近一次探测成功的时刻

    def get(self, key: str, probe: Callable[[], bool]) -> bool:
        now = time.monotonic()
        hit = self._cache.get(key)
        if hit is not None and now - hit[0] < self._ttl:
            return hit[1]
        try:
            ok = bool(probe())
        except Exception:  # noqa: BLE001 — 探测失败按不可用处理（交给 last-good 宽限）
            ok = False
        if ok:
            self._last_good[key] = now
        else:
            last = self._last_good.get(key)
            if last is not None and now - last < self._grace:
                ok = True  # last-good 宽限：瞬态失败不剥工具集
        self._cache[key] = (now, ok)
        return ok

    def clear(self) -> None:
        self._cache.clear()
        self._last_good.clear()


# 全工具共享的可用性缓存（key=工具名）；进程级，天然随 TTL 衰减
_tool_avail_cache = AvailabilityCache()


def set_tool_cancel(event: Any) -> None:
    """注入当前线程的工具取消信号（agent 每次 handler 调用前后设置/清理）。"""
    _tool_local.cancel = event


def tool_cancelled() -> bool:
    ev = getattr(_tool_local, "cancel", None)
    return ev is not None and ev.is_set()


class TodoList:
    """Agent 维护的结构化任务清单，通过 todo_write 工具更新。"""

    def __init__(self):
        self.items: list[dict] = []

    def update(self, todos: list[dict]) -> list[dict]:
        """规范化并替换当前清单。status 仅接受 pending / doing / done / skipped。

        v2.26：条目补 title（=content）与 id（序号）——前端 TodoPanel 渲染用；
        content 保留（工具结果回传/事件总线等现有消费方不受影响）。
        """
        normalized: list[dict] = []
        for entry in (todos or []):
            s = entry.get("status", "pending")
            if s not in ("pending", "doing", "done", "skipped"):
                s = "pending"
            content = str(entry.get("content", ""))
            normalized.append({
                "id": f"t{len(normalized)}",
                "content": content,
                "title": content,
                "status": s,
            })
        self.items = normalized
        return self.items


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], str]
    # 只读工具：不修改磁盘/系统状态。规划阶段只暴露只读工具。
    readonly: bool = False
    # 可用性门控（v2.27 吸收 hermes L4 check_fn）：返回 False 时工具从 LLM schema 隐藏
    # （零 schema 占用）；None = 恒可用。判定结果经 AvailabilityCache TTL 缓存 + last-good 宽限。
    check_fn: Callable[[], bool] | None = None

    def schema(self) -> dict[str, Any]:
        required = [n for n, s in self.parameters.items() if not s.get("optional")]
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": self.parameters,
                    "required": required,
                },
            },
        }

    def is_available(self) -> bool:
        """可用性判定（TTL 30s 缓存 + last-good 60s 宽限，对齐 hermes registry）。

        瞬态探测失败（如 RAG 加载抖动）在宽限期内不剥掉工具集——
        模型侧表现为偶尔不可见，好过工具集反复横跳。
        """
        if self.check_fn is None:
            return True
        return _tool_avail_cache.get(self.name, self.check_fn)

    def validate(self, args: dict[str, Any]) -> str | None:
        """校验入参：必填缺失、类型不匹配时返回错误信息，否则返回 None。

        工业 Agent 标准做法：参数在进入 handler 之前统一校验，
        拒绝非法输入，避免工具内部收到脏数据。
        错误文案带引导修正提示（对齐 OpenCode InvalidArgumentsError）：
        模型看到的是"怎么改"，而不是冷冰冰的报错。
        """
        known = set(self.parameters)
        unknown = set(args) - known
        if unknown:
            return (
                f"未知参数: {sorted(unknown)}（本工具支持: {sorted(known)}）。"
                "请移除未知参数、只保留工具 schema 中声明的参数后重试。"
            )
        for name, spec in self.parameters.items():
            if name not in args:
                # required 字段缺省
                if not spec.get("optional"):
                    optional_names = [n for n, s in self.parameters.items() if s.get("optional")]
                    hint = f"（可选参数: {', '.join(optional_names)}）" if optional_names else ""
                    return f"缺少必填参数: {name}{hint}。请补全该参数后重试。"
                continue
            value = args[name]
            expected = spec.get("type")
            if expected == "string" and not isinstance(value, str):
                return f"参数 {name} 应为 string，收到 {type(value).__name__}。请转换为字符串后重试。"
            if expected == "integer":
                if isinstance(value, bool) or not isinstance(value, int):
                    return f"参数 {name} 应为 integer，收到 {type(value).__name__}。请传入整数后重试。"
            if expected == "boolean" and not isinstance(value, bool):
                return f"参数 {name} 应为 boolean，收到 {type(value).__name__}。请传 true/false 后重试。"
        return None


def _resolve_path(root: str, rel: str) -> str:
    """把工具传入的路径解析为绝对路径，防止越出项目根目录。

    基于 realpath 规范化比较（展开 symlink / `..`），防止字符串前缀绕行。
    """
    joined = os.path.realpath(os.path.join(root, rel))
    root_abs = os.path.realpath(root)
    if not joined.startswith(root_abs + os.sep) and joined != root_abs:
        raise ValueError(f"路径越出项目根目录: {rel}")
    return joined


def _approval_family(cmd: str) -> str:
    """审批令牌的命令族：首词（git 精确到子命令，如 `git commit`）。

    `del 1.csv` / `del old.txt` → del；`git commit -m x` / `git commit -m y` → git commit。
    """
    tokens = [t.lower() for t in _cmd_tokens(cmd)]
    if not tokens:
        return ""
    if tokens[0] == "git" and len(tokens) > 1:
        return f"git {tokens[1]}"
    return tokens[0]


# 永久白名单文件（v2.27 吸收 hermes L2）：permissions.approved_families 列表。
# 独立于 config.yaml（agent 自身工具被 protected_substrings("data") 拦截，不能改它）——
# 落 data/ 受保护且 gitignore，用户审批的 always 白名单是运行时数据不是配置。
_WHITELIST_FILENAME = "approved_families.yaml"


def _load_approved_families(path: str | None) -> set[str]:
    """加载永久白名单：{permissions: {approved_families: [...]}} → set。"""
    if not path or not os.path.isfile(path):
        return set()
    try:
        import yaml

        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        families = (data.get("permissions", {}) or {}).get("approved_families", []) or []
        return {str(x).strip().lower() for x in families if str(x).strip()}
    except Exception:  # noqa: BLE001 — 白名单文件损坏不阻断启动，视同空白名单
        return set()


def _persist_approved_family(path: str | None, family: str, cache: set[str]) -> None:
    """把命令族写入永久白名单（always 作用域）。path 为 None 时降级为仅会话。"""
    if not path:
        return
    cache.add(family)
    try:
        import yaml

        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(
                {"permissions": {"approved_families": sorted(cache)}},
                f, allow_unicode=True, sort_keys=False,
            )
    except OSError:  # 落盘失败降级为会话级，不阻塞审批
        pass


# 工具结果失败前缀（v2.26 评审：单一事实来源）——agent._tool_status 与 audit 判定共用。
# 前缀与实际拦截/失败返回文本对齐（2026-08-24 修正两处历史问题）：
#   ① "受保护区域" 原为死标记——实际文本是「该路径位于受保护区域」，导致受保护拦截
#      从未被判 failed（终态判定失真）；② "参数错误" 前缀过宽——收紧为 "参数错误: "
#      防误判「参数错误地处理了」类正常文本。
FAILED_MARKERS = (
    "[run-failed]", "工具执行异常", "参数错误: ", "参数校验失败",
    "该命令包含被禁止", "用户拒绝了命令审批", "安全拒绝",
    "[doom-loop]", "路径越出", "该路径位于受保护区域", "禁止修改此类型文件",
)


def is_failed_result(result: str) -> bool:
    """工具结果是否失败终态（前缀匹配 FAILED_MARKERS）。"""
    return any(result.startswith(m) for m in FAILED_MARKERS)


def make_engine_tools(
    project_root: str,
    interactive_confirm: bool = False,
    confirm: Callable[[str, dict[str, Any]], bool] | None = None,
    snapshot_manager=None,
    memory_store=None,
    editable_exts: tuple[str, ...] = (".py", ".yaml", ".yml", ".md", ".txt", ".json"),
    protected_substrings: tuple[str, ...] = ("checkpoints", ".git", "__pycache__", "data", "node_modules"),
    policy: SafetyPolicy | None = None,
    protected_root: str | None = None,
    approve_commands: bool = False,
    todo_list: TodoList | None = None,
    approve_token_ttl: float = 0,
    rag_kb=None,
    clarify: Callable[[str, list[str] | None], str] | None = None,
    approve_whitelist_path: str | None = None,
    run_memory_mb: int = 0,
) -> list[Tool]:
    """装配引擎通用工具（read/grep/list/run/edit/write/memory/todo_write/rag_search）。

    领域专用工具由应用层工厂（teaching/tools.py）装配，与本列表合并。
    clarify（v2.22）：引擎澄清协议回调（agent.request_clarification）——工具参数
    缺失/含糊时主动提问，不依赖模型瞎猜；None = 无通道，按参数错误处理。
    approve_whitelist_path（v2.27 吸收 hermes L2）：审批「always」作用域的永久白名单
    文件（YAML: permissions.approved_families）；None = 不持久化（always 降级会话）。
    """
    root = os.path.abspath(project_root)
    policy = policy or SafetyPolicy()
    # 审批令牌缓存：命令族 → 到期时刻（monotonic）。批准一次，ttl 内同类命令免确认。
    _approval_cache: dict[str, float] = {}
    # L2 审批作用域（v2.27）：session=进程内存免确认；always=永久白名单文件
    _session_approved: set[str] = set()
    _approved_families: set[str] = _load_approved_families(approve_whitelist_path)

    def _guard_rel(path: str) -> str | None:
        """返回相对「受保护根」的路径段用于清单匹配；不在受保护根内返回 None（不拦截）。

        受保护清单只为保护智能体自身核心文件而设：外部项目（agent_root 之外）只受
        editable_exts / 快照约束，不受开发期清单误伤（如外部项目里恰好有 README.md）。
        未指定 protected_root 时沿用旧行为（以项目根为受保护根）。
        """
        guard_base = os.path.abspath(protected_root) if protected_root else root
        rel = os.path.relpath(path, guard_base)
        if rel == os.pardir or rel.startswith(os.pardir + os.sep):
            return None
        return rel

    def _guard_path(path: str, verb: str) -> str | None:
        """受保护清单判定：返回拒绝原因文本；未命中返回 None。

        单一事实来源（v2.26 评审发现 5）：edit/write 共用——原两处逐字重复。
        匹配语义（v2.27 注释对齐）：路径段**精确匹配**（guard_rel.split(os.sep)），
        非子串——`data_analysis` 不会被 `data` 拦截；勿误以为子串匹配而放松清单。
        """
        guard_rel = _guard_rel(path)
        if guard_rel is not None and any(
            seg in guard_rel.split(os.sep) for seg in protected_substrings if seg in guard_rel
        ):
            return f"该路径位于受保护区域，禁止{verb}: {path}"
        return None

    def read_file(args: dict[str, Any]) -> str:
        raw = str(args.get("path", "") or "").strip()
        if not raw:
            # 澄清协议（v2.22）：路径缺失时主动提问，不瞎猜
            if clarify:
                answer = clarify("要读取哪个文件？请给出项目内文件路径。").strip()
                if answer:
                    raw = answer
                    args = {**args, "path": answer}
                else:
                    return "参数错误: 缺少 path"
        path = _resolve_path(root, raw)
        if not os.path.isfile(path):
            return f"文件不存在: {raw}"
        if os.path.getsize(path) > 2 * 1024 * 1024:
            return f"文件过大（>2MB），请用 grep 或缩小读取范围: {args['path']}"
        # 二进制嗅探：含 null 字节的文件不能当文本读（曾把 meter.db 等运行时数据喂给模型）
        with open(path, "rb") as fb:
            if is_binary_head(fb.read(512)):
                return f"二进制文件（无法作为文本读取）: {args['path']}"
        line_range = args.get("line_range", "")
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        start, end = 0, len(lines)
        if line_range:
            m = re.match(r"^(\d+)(?:\s*[-:]\s*(\d+))?$", line_range.strip())
            if m:
                start = max(0, int(m.group(1)) - 1)
                end = int(m.group(2)) if m.group(2) else start + 1
        if end - start > MAX_READ_LINES:
            end = start + MAX_READ_LINES
        body = lines[start:end]
        numbered = "".join(f"{i + start + 1}: {line}" for i, line in enumerate(body))
        return f"{path}（第 {start + 1}-{end} 行）:\n{numbered}"

    def grep(args: dict[str, Any]) -> str:
        pattern = args["pattern"]
        sub = args.get("path", ".")
        search_root = os.path.realpath(os.path.join(root, sub))
        root_abs = os.path.realpath(root)
        if not (search_root.startswith(root_abs + os.sep) or search_root == root_abs):
            return f"路径越出项目根目录: {sub}"
        if os.path.isfile(search_root):
            # 模型常把文件路径当目录传——os.walk 对文件返回空，会静默「无匹配」（露娜事故）
            return f"path 指向的是文件而非目录（{sub}）——grep 只搜索目录；查看文件内容请用 read 工具"
        results: list[str] = []
        try:
            regex = re.compile(pattern)
        except re.error as e:
            return f"正则错误: {e}"
        # 跳过隐藏目录、.git、大型缓存目录、运行时数据与 vendor 镜像树（v2.16 防 grep 卡死）
        skip = {
            ".git", ".pytest_cache", "__pycache__", ".venv", "node_modules", "checkpoints", "data",
            # vendor 镜像/第三方源码（docs 下 deepseek-harness/opencode/openworker 等 GB 级）
            "deepseek-harness-master", "opencode-dev", "openworker", "claw-code", "vendor",
            # 2026-08-25 补全：docs/ 下其余调研镜像树（codex/crewAI/deepagents/hermes/langchain 共约 4.8 万文件）
            # ——曾致全项目 grep 扫描文件数超 MAX_GREP_FILES 预算提前停止，engine/teaching/tests 等
            # 后序目录（字母序 docs < engine < teaching）永远搜不到（露娜 grep 命中不了事故根因）
            "codex-main", "crewAI-main", "deepagents-main", "hermes-agent-main", "langchain-master",
            # 上面这些**保留**：`openworker` / `claw-code` / `vendor` 不带镜像后缀，约定判据覆盖不到。
            # 但 issues/main/dev 后缀的镜像树不再逐棵登记——见下方 vendor_mirror_suffixes（2026-09-15）
            # 运行时数据（搜索代码不该扫进这些）
            "memory", "sessions", "snapshots", "logs", "rag_index", "dist", "imported_personas",
        }
        # docs/ 下的调研镜像树按**命名约定**跳过（2026-09-15 根治）：
        # 同一事故已复发三次（v2.16 deepseek-harness / 2026-08-25 codex 等 / 2026-09-15 openclaw-main
        # 4.28 万文件），根因都不是名单写错，而是「下载一棵新镜像树 = 要记得手改这个名单」。
        # 下载的第三方源码包默认目录名带 -main/-master/-dev 后缀，故此处按后缀判，且**只在 docs/ 这层生效**
        # （docs/ 是资料区；别处的同名目录不受影响，也不误伤 docs 下的中文资料目录如 K12题库/课标OCR）。
        vendor_mirror_suffixes = ("-main", "-master", "-dev")
        # 运行时数据/二进制扩展名：搜索代码时不该扫进结果（曾扫出 meter.db 乱码与 L1 追踪记录）
        skip_exts = (".pyc", ".jpg", ".png", ".pt", ".npy", ".db", ".db-wal", ".db-shm", ".log", ".jsonl")
        scanned = 0
        for dirpath, dirnames, filenames in os.walk(search_root):
            at_docs = os.path.basename(dirpath) == "docs"
            dirnames[:] = [
                d
                for d in dirnames
                if d not in skip
                and not (at_docs and d.endswith(vendor_mirror_suffixes))
            ]
            for fn in filenames:
                scanned += 1
                if tool_cancelled():
                    return "已中断（用户停止）"
                if scanned > MAX_GREP_FILES:
                    results.append(f"…（扫描文件数超 {MAX_GREP_FILES}，已停止。请用 grep 的 path 参数收窄范围）")
                    return "\n".join(results)
                if fn.endswith(skip_exts):
                    continue
                full = os.path.join(dirpath, fn)
                try:
                    # 二进制嗅探：含 null 字节的文件（未知扩展名）直接跳过
                    with open(full, "rb") as fb:
                        if is_binary_head(fb.read(512)):
                            continue
                    with open(full, encoding="utf-8", errors="replace") as f:
                        for i, line in enumerate(f, 1):
                            if regex.search(line):
                                rel = os.path.relpath(full, root)
                                results.append(f"{rel}:{i}: {line.rstrip()[:160]}")
                                if len(results) >= MAX_GREP_MATCHES:
                                    results.append("...（结果过多，请收窄 pattern）")
                                    return "\n".join(results)
                except OSError:
                    continue
        out = "\n".join(results) if results else f"无匹配: {pattern}"
        # 搜索盲区告知纪律（2026-08-15）：性能盲区必须告知，防「把没搜到当不存在」的误判
        # （TRAE 事故教训）。只标注用户可能关心的 data/ 与运行时数据扩展名；
        # .git/.venv/__pycache__ 等纯工程噪声仍静默。search_root 下存在 data 目录才提示。
        if os.path.isdir(os.path.join(search_root, "data")):
            out += (
                "\n（注：已跳过 data/ 目录与运行时数据文件（.db/.log/.jsonl 等，性能保护）。"
                "需要搜索其中内容请用 grep 的 path 参数指定 data/ 等子目录，或 read 显式读取）"
            )
        return out

    def list_dir(args: dict[str, Any]) -> str:
        sub = args.get("path", ".")
        path = _resolve_path(root, sub)
        if not os.path.isdir(path):
            return f"目录不存在: {args.get('path', '.')}"
        entries = sorted(os.listdir(path))
        lines = []
        for e in entries:
            if e in {".git", "__pycache__"}:
                continue
            full = os.path.join(path, e)
            marker = "/" if os.path.isdir(full) else ""
            lines.append(f"{e}{marker}")
        return f"目录 {args.get('path', '.')}:\n" + "\n".join(lines)

    def run(args: dict[str, Any]) -> str:
        cmd = str(args.get("command", "") or "").strip()
        if not cmd:
            # 澄清协议（v2.22）：命令缺失时主动提问，不瞎猜
            if clarify:
                answer = clarify("要执行什么命令？请给出完整命令。").strip()
                if answer:
                    cmd = answer
                    args = {**args, "command": answer}
                else:
                    return "参数错误: 缺少 command"
            else:
                return "参数错误: 缺少 command"
        # 钳制超时（v2.14）：模型可请求任意大 timeout 挂住 worker 线程——上限 300s
        timeout = max(1, min(int(args.get("timeout", 10)), 300))
        scope = validate_command_paths(cmd, (root,))
        if not scope.allowed:
            return f"命令引用的路径越出工作区，已拦截: {scope.candidate}（解析为 {scope.resolved}）"
        verdict = policy.classify_command(cmd)
        if verdict == "deny":
            return f"该命令包含被禁止的片段，不可审批放行: {cmd}"
        approved = False
        if verdict == "ask":
            family = _approval_family(cmd)
            now = time.monotonic()
            # L2 审批作用域判定顺序（v2.27 吸收 hermes approval.py）：
            #   1. always 永久白名单（跨进程持久化）
            #   2. session 进程内免确认
            #   3. 旧 TTL 令牌（approve_token_ttl 兼容路径）
            #   4. 弹窗审批（confirm 可返回 True/"once"/"session"/"always"）
            if family and family in _approved_families:
                approved = True  # always：永久白名单，静默放行
            elif family and family in _session_approved:
                approved = True  # session：本进程免确认
            elif approve_token_ttl > 0 and _approval_cache.get(family, 0.0) > now:
                approved = True  # TTL 令牌未过期
            elif approve_commands and confirm is not None:
                decision = confirm("run", args)
                approved = decision is True or decision in ("once", "session", "always")
                if not approved:
                    return "用户拒绝了命令审批"
                scope = decision if isinstance(decision, str) else ""
                if scope == "always":
                    # 永久白名单：落盘（无路径时降级会话）。白名单文件在 data/ 受保护区，
                    # agent 自身工具改不了它——写入只可能来自用户审批（对齐 hermes）
                    _persist_approved_family(approve_whitelist_path, family, _approved_families)
                elif scope == "session":
                    _session_approved.add(family)
                elif approve_token_ttl > 0 and family:
                    # 旧语义：bool True → 写 TTL 令牌（60s 内同类免确认）
                    if len(_approval_cache) >= 32:
                        expired = [k for k, exp in _approval_cache.items() if exp <= now]
                        for k in expired:
                            del _approval_cache[k]
                    _approval_cache[family] = now + approve_token_ttl
            else:
                return f"安全拒绝: 命令不在白名单中（审批未开启或不可用）: {cmd}"
        result = run_command(cmd, cwd=root, timeout=timeout, policy=policy, approved=approved, memory_limit_mb=run_memory_mb or None)
        if not result.ok:
            # 结构化失败标记：agent 调试闭环据此判定失败，不再靠子串猜
            return f"[run-failed] {result.error or result.output or '命令执行失败'}"
        return result.output or "（无输出）"

    def edit(args: dict[str, Any]) -> str:
        """修改文件。权限校验 → 快照备份 → 替换 → 返回结果。"""
        path = _resolve_path(root, args["path"])
        if not os.path.isfile(path):
            return f"文件不存在: {args['path']}"
        ext = os.path.splitext(path)[1].lower()
        if ext not in editable_exts:
            return f"禁止修改此类型文件（{ext}）。可编辑类型: {', '.join(editable_exts)}"
        guard_err = _guard_path(path, "修改")
        if guard_err:
            return guard_err
        if interactive_confirm and confirm and not confirm("edit", args):
            return "用户取消了文件修改"

        old = args.get("old_string", "")
        new = args.get("new_string", "")
        if args.get("append"):
            with open(path, encoding="utf-8", errors="replace") as f:
                content = f.read()
            backed_up = bool(snapshot_manager and snapshot_manager.backup_before_edit(path))
            with open(path, "a", encoding="utf-8") as f:
                # v2.26 评审 P2-4：原三元表达式两分支恒等（死代码误导）——清理，保持原样追加
                f.write(new)
            return f"已追加内容到 {args['path']}（快照备份: {backed_up}）"
        if not old:
            return "缺少 old_string（要替换的原文）或 append=True"

        with open(path, encoding="utf-8", errors="replace") as f:
            content = f.read()
        if old not in content:
            return f"未在 {args['path']} 中找到要替换的内容:\n{old[:200]}"
        count = content.count(old)
        if count > 1 and not args.get("replace_all"):
            return f"找到 {count} 处匹配，请用 replace_all=True 或提供更精确的 old_string"
        backed_up = bool(snapshot_manager and snapshot_manager.backup_before_edit(path))
        new_content = content.replace(old, new) if args.get("replace_all") else content.replace(old, new, 1)
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_content)
        return f"已修改 {args['path']}（快照备份: {backed_up}，替换 {1 if not args.get('replace_all') else count} 处）"

    def write_file(args: dict[str, Any]) -> str:
        """创建新文件（自动创建父目录）。已存在则拒绝，避免覆盖已有内容。"""
        path = _resolve_path(root, args["path"])
        rel = os.path.relpath(path, root)
        if rel.startswith(".."):
            return f"路径越出项目根目录: {args['path']}"
        guard_err = _guard_path(path, "写入")
        if guard_err:
            return guard_err
        ext = os.path.splitext(path)[1].lower()
        if ext not in editable_exts:
            # 空扩展名同样拒绝（v2.27 审核 ②）：.env/Dockerfile 等无扩展名文件
            # 不在 editable 清单，也常不在受保护清单——一律禁止创建
            return f"禁止创建此类型文件（{ext or '(无扩展名)'}）。可创建类型: {', '.join(editable_exts)}"
        if os.path.exists(path):
            return f"文件已存在: {args['path']}（如需修改请用 edit 工具）"
        if interactive_confirm and confirm and not confirm("write", args):
            return "用户取消了创建文件"
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        content = args.get("content", "")
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return f"已创建文件 {args['path']}（{len(content)} 字符）"

    def memory_search(args: dict[str, Any]) -> str:
        """检索记忆库：返回与问题最相关的沉淀条目（报错/坑/案例）。"""
        if not memory_store:
            return "记忆功能未启用"
        query = args["query"]
        hits = memory_store.search_text(query)
        if not hits:
            return "记忆库无相关条目。可用 memory_save 沉淀这条经验。"
        parts = []
        for h in hits:
            parts.append(f"### {h.topic} (相关度 {h.score})\n{h.content}")
        return "\n\n".join(parts)

    def memory_save(args: dict[str, Any]) -> str:
        """沉淀一条经验到记忆库：topic 为话题关键词，content 为要记录的内容。"""
        topic = args["topic"]
        content = args["content"]
        if not memory_store:
            return "记忆功能未启用"
        kind = args.get("kind", "fact")
        if kind not in ("fact", "procedure"):
            return "参数错误: kind 仅支持 fact / procedure"
        if args.get("overwrite"):
            path = memory_store.save(topic, content, append=False, kind=kind)
        else:
            path = memory_store.save(topic, content, append=True, kind=kind)
        return f"已保存记忆: {os.path.relpath(path, root)}"

    def todo_write(args: dict[str, Any]) -> str:
        """更新结构化任务清单。每项包含 content（描述）和 status（pending/doing/done/skipped）。

        适用场景：problem decomposition / task path / progress check / code change checklist。
        每次调用完整替换清单（合并旧清单请在调用前自行整理）。
        """
        todos = args.get("todos", [])
        if not isinstance(todos, list):
            return "参数错误: todos 应为数组"
        if todo_list is None:
            return "任务清单未启用"
        items = todo_list.update(todos)
        return json.dumps(items, ensure_ascii=False)

    def rag_search(args: dict[str, Any]) -> str:
        """从 RAG 知识库检索相关片段，返回带来源章节的上下文。"""
        if not rag_kb:
            return "RAG 知识库未启用"
        query = args["query"]
        try:
            hits = rag_kb.search(query)
        except Exception as e:  # noqa: BLE001
            return f"RAG 检索异常: {e}"
        if not hits:
            return "RAG 知识库无相关片段。可用 read/grep 直接读源码。"
        parts = []
        for h in hits:
            text = h.text.strip().replace("\n", " ")
            if len(text) > 800:
                text = text[:800] + "…"
            parts.append(f"【{h.section}】(相关度 {h.score:.3f})\n{text}")
        return "\n\n".join(parts)

    tools = [
        Tool(
            name="read",
            description="读取项目内文件内容。参数 line_range 可选，如 '1-50' 或 '10'，"
            "用于逐行讲解代码。超过 2000 行自动截断。",
            parameters={
                "path": {"type": "string", "description": "相对于项目根的文件路径"},
                "line_range": {"type": "string", "description": "行范围，如 '1-50' 或 '10'（可选）", "optional": True},
            },
            handler=read_file,
            readonly=True,
        ),
        Tool(
            name="grep",
            description="在项目内搜索正则表达式，返回 文件名:行号:内容。用于定位实现。"
            "默认跳过 data/ 目录与运行时数据文件（.db/.log/.jsonl 等，性能保护）——"
            "需要在 data/ 里搜索时，必须用 path 参数指定子目录（如 path='data'），"
            "否则结果会附跳过提示、可能搜不到内容。",
            parameters={
                "pattern": {"type": "string", "description": "正则表达式"},
                "path": {"type": "string", "description": "搜索子目录（可选，默认整个项目；搜 data/ 等默认跳过目录时用本参数指定）", "optional": True},
            },
            handler=grep,
            readonly=True,
        ),
        Tool(
            name="list",
            description="列出项目内目录内容。用于了解结构。",
            parameters={
                "path": {"type": "string", "description": "目录路径（可选，默认根目录）", "optional": True},
            },
            handler=list_dir,
            readonly=True,
        ),
        Tool(
            name="run",
            description="执行命令。只读白名单命令（git log/status/diff、findstr 等）直接执行；"
            "其余命令（如 python -c、del、move 等）在执行阶段会弹出审批窗口，用户批准后才真正执行，"
            "危险片段（rm -rf、管道、重定向等）会被系统直接拦截。",
            parameters={
                "command": {"type": "string", "description": "要执行的命令"},
                "timeout": {"type": "integer", "description": "超时秒数（默认 10）", "optional": True},
            },
            handler=run,
        ),
        Tool(
            name="edit",
            description="修改项目内代码或配置文件（.py/.yaml/.yml/.md/.txt/.json）。"
            "修改前自动快照备份，可回滚。参数 old_string 为要替换的原文，new_string 为新内容。"
            "若要追加到文件末尾，传 append=true。",
            parameters={
                "path": {"type": "string", "description": "相对于项目根的文件路径"},
                "old_string": {"type": "string", "description": "要替换的原文（append 时可不填）"},
                "new_string": {"type": "string", "description": "新内容"},
                "replace_all": {"type": "boolean", "description": "替换所有匹配（默认只替换第一处）", "optional": True},
                "append": {"type": "boolean", "description": "true 时把 new_string 追加到文件末尾", "optional": True},
            },
            handler=edit,
        ),
        Tool(
            name="write",
            description="创建新文件（自动创建父目录）。仅执行阶段可用。文件已存在时拒绝（改用 edit）。"
            "可创建类型: .py/.yaml/.yml/.md/.txt/.json（无扩展名文件禁止创建）。",
            parameters={
                "path": {"type": "string", "description": "相对于项目根的文件路径"},
                "content": {"type": "string", "description": "要写入的文件内容"},
            },
            handler=write_file,
        ),
        Tool(
            name="memory_search",
            description="检索记忆库：按问题查找历史沉淀的高频报错/新手坑/优化案例，"
            "用于复用经验而非凭空猜测。",
            parameters={
                "query": {"type": "string", "description": "搜索关键词/问题描述"},
            },
            handler=memory_search,
            readonly=True,
            check_fn=lambda: memory_store is not None,
        ),
        Tool(
            name="memory_save",
            description="沉淀一条经验到记忆库：当解决了一个有价值的报错/坑/案例时调用，"
            "供以后同类问题复用。topic 为话题关键词（如 dpo-rejected），content 为完整经验。"
            "【禁止沉淀（Do NOT capture）】① 环境依赖失败（装不上库/pip 报错——环境问题非可复用经验）；"
            "② 负面声明（“我做不到 X”——能力边界不是经验）；③ 瞬态错误（一次性超时/偶发——不可复现）；"
            "④ 一次性任务（特定路径的一次性修复——无复用价值）；⑤ 未解决的失败（没搞定——只有结论才沉淀）。",
            parameters={
                "topic": {"type": "string", "description": "话题关键词"},
                "content": {"type": "string", "description": "要记录的经验内容"},
                "kind": {"type": "string", "description": "fact=关于用户的事实；procedure=可复用的做法/排查流程（检索加权优先）。默认 fact", "optional": True},
                "overwrite": {"type": "boolean", "description": "true 时覆盖同话题旧内容", "optional": True},
            },
            handler=memory_save,
            check_fn=lambda: memory_store is not None,
        ),
        Tool(
            name="todo_write",
            description="更新结构化任务清单（覆盖式）。每项 content 描述、status 状态。"
            "适用：拆解问题后列出分步计划、任务路径里程碑、进度检查、代码修改清单。"
            "完成后标记 status=done，跳过标记 status=skipped。每次调用完整替换；"
            "如需保留旧项，请在调用前整理合并。",
            parameters={
                "todos": {
                    "type": "array",
                    "description": "任务项列表，每项为 {content: 任务描述, status: pending|doing|done|skipped}",
                    "items": {
                        "type": "object",
                        "properties": {
                            "content": {"type": "string", "description": "任务描述"},
                            "status": {"type": "string", "description": "状态: pending(待办)/doing(进行中)/done(完成)/skipped(跳过)"},
                        },
                    },
                },
            },
            handler=todo_write,
            readonly=True,
            check_fn=lambda: todo_list is not None,
        ),
    ]
    if rag_kb is not None:
        tools.append(
            Tool(
                name="rag_search",
                description="从 RAG 知识库（大模型教程《第6章 大语言模型》）检索与问题相关的知识点片段，"
                "返回带来源章节（如 6.4 预训练）的上下文。讲概念时优先调用，避免凭空讲解。",
                parameters={
                    "query": {"type": "string", "description": "搜索关键词/问题描述"},
                },
                handler=rag_search,
                readonly=True,
            )
        )
    return tools
