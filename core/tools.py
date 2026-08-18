"""Function Calling 工具注册与执行。

每个工具是 (name, description, parameters_schema, handler)。handler 返回字符串，
agent 主循环将其作为 tool 消息注入上下文。参数校验复用 JSON Schema 基础校验。

工具清单:
  read    读取文件（教学逐行讲解基础）
  grep    正则搜索定位实现
  list    目录结构
  run     只读命令执行（白名单受限）
  edit    修改代码/配置（权限校验 + 修改前快照备份）
  memory  记忆检索 / 沉淀（长记忆：高频报错、新手坑、案例）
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
from .uploads import read_upload_handler
# 教学专用工具（数学/语文/英语/编程）在 teaching/ 包——core 不携带具体学科知识。
# 统一用包前缀导入（与 cli/server/测试一致），不依赖项目根在 sys.path 的隐式前提
from luna_agent.teaching.chinese import chinese_quiz, chinese_verify
from luna_agent.teaching.code import code_quiz_handler, code_run_handler
from luna_agent.teaching.english import english_quiz_handler
from luna_agent.teaching.math import math_calc, math_problem, math_verify
from luna_agent.teaching.render import render_handler

MAX_READ_LINES = 2000
MAX_GREP_MATCHES = 40
MAX_GREP_FILES = 20000  # grep 单次扫描文件数预算（防扫进巨型 vendor 镜像树导致卡死，超限即停）

# 工具可取消（v2.16）：每轮请求的 cancel_event 经 agent._execute_tool 注入线程局部，
# 长耗时工具（grep 的 os.walk 等）周期性检查 tool_cancelled() 实现真正可中断。
_tool_local = threading.local()


def set_tool_cancel(event: Any) -> None:
    """注入当前线程的工具取消信号（agent 每次 handler 调用前后设置/清理）。"""
    _tool_local.cancel = event


def tool_cancelled() -> bool:
    ev = getattr(_tool_local, "cancel", None)
    return ev is not None and ev.is_set()

# 数学/语文/英语的教学专用实现已迁至 teaching/ 包（math.py / chinese.py / english.py）——
# core 只保留通用框架：本文件仅做工具注册（import 见文件头）。


class TodoList:
    """Agent 维护的结构化任务清单，通过 todo_write 工具更新。"""

    def __init__(self):
        self.items: list[dict] = []

    def update(self, todos: list[dict]) -> list[dict]:
        """规范化并替换当前清单。status 仅接受 pending / doing / done / skipped。"""
        normalized: list[dict] = []
        for entry in (todos or []):
            s = entry.get("status", "pending")
            if s not in ("pending", "doing", "done", "skipped"):
                s = "pending"
            normalized.append({
                "content": str(entry.get("content", "")),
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


def make_tools(
    project_root: str,
    interactive_confirm: bool = False,
    confirm: Callable[[str, dict[str, Any]], bool] | None = None,
    snapshot_manager=None,
    memory_store=None,
    editable_exts: tuple[str, ...] = (".py", ".yaml", ".yml", ".md", ".txt", ".json"),
    protected_substrings: tuple[str, ...] = ("checkpoints", ".git", "__pycache__", "data", "node_modules"),
    policy: SafetyPolicy | None = None,
    rag_kb=None,
    protected_root: str | None = None,
    approve_commands: bool = False,
    todo_list: TodoList | None = None,
    ask_callback: Callable[[str, list[str], bool, bool], dict] | None = None,
    approve_token_ttl: float = 0,
    english_grades: dict | None = None,
    uploads_dir: str | None = None,
    generated_dir: str | None = None,
    learner_store=None,
) -> list[Tool]:
    root = os.path.abspath(project_root)
    policy = policy or SafetyPolicy()
    # 英语课标基准：优先调用方传入（agent 从配置注入），缺省回退 DEFAULT_CONFIG（三处同步）
    if english_grades is None:
        from .config import DEFAULT_CONFIG

        english_grades = DEFAULT_CONFIG.get("english", {}).get("grades", {})
    # 附件目录：优先调用方传入；缺省回退智能体包根 data/uploads
    if uploads_dir is None:
        uploads_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "uploads")
    # 绘图产物目录（render 工具）：缺省回退智能体包根 data/generated
    if generated_dir is None:
        generated_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "generated")
    # 审批令牌缓存：命令族 → 到期时刻（monotonic）。批准一次，ttl 内同类命令免确认。
    _approval_cache: dict[str, float] = {}

    def _guard_rel(path: str) -> str | None:
        """返回相对「受保护根」的路径段用于清单匹配；不在受保护根内返回 None（不拦截）。

        受保护清单只为保护智能体自身核心文件而设：学习者项目（agent_root 之外）只受
        editable_exts / 快照约束，不受开发期清单误伤（如外部项目里恰好有 README.md）。
        未指定 protected_root 时沿用旧行为（以项目根为受保护根）。
        """
        guard_base = os.path.abspath(protected_root) if protected_root else root
        rel = os.path.relpath(path, guard_base)
        if rel == os.pardir or rel.startswith(os.pardir + os.sep):
            return None
        return rel

    def read_file(args: dict[str, Any]) -> str:
        path = _resolve_path(root, args["path"])
        if not os.path.isfile(path):
            return f"文件不存在: {args['path']}"
        if os.path.getsize(path) > 2 * 1024 * 1024:
            return f"文件过大（>2MB），请用 grep 或缩小读取范围: {args['path']}"
        # 二进制嗅探：含 null 字节的文件不能当文本读（曾把 meter.db 等运行时数据喂给模型）
        with open(path, "rb") as fb:
            if b"\x00" in fb.read(512):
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
            # 运行时数据（搜索代码不该扫进这些）
            "memory", "sessions", "snapshots", "logs", "rag_index", "dist", "imported_personas",
        }
        # 运行时数据/二进制扩展名：搜索代码时不该扫进结果（曾扫出 meter.db 乱码与 L1 追踪记录）
        skip_exts = (".pyc", ".jpg", ".png", ".pt", ".npy", ".db", ".db-wal", ".db-shm", ".log", ".jsonl")
        scanned = 0
        for dirpath, dirnames, filenames in os.walk(search_root):
            dirnames[:] = [d for d in dirnames if d not in skip]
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
                        if b"\x00" in fb.read(512):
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
        cmd = args["command"]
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
            if approve_token_ttl > 0 and _approval_cache.get(family, 0.0) > now:
                approved = True  # 同类命令审批令牌未过期，直接放行
            elif approve_commands and confirm is not None:
                approved = confirm("run", args)
                if not approved:
                    return "用户拒绝了命令审批"
                if approve_token_ttl > 0 and family:
                    # 写 token 前清理过期条目，防 cache 无限增长
                    if len(_approval_cache) >= 32:
                        expired = [k for k, exp in _approval_cache.items() if exp <= now]
                        for k in expired:
                            del _approval_cache[k]
                    _approval_cache[family] = now + approve_token_ttl
            else:
                return f"安全拒绝: 命令不在白名单中（审批未开启或不可用）: {cmd}"
        result = run_command(cmd, cwd=root, timeout=timeout, policy=policy, approved=approved)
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
        guard_rel = _guard_rel(path)
        if guard_rel is not None and any(
            seg in guard_rel.split(os.sep) for seg in protected_substrings if seg in guard_rel
        ):
            return f"该路径位于受保护区域，禁止修改: {args['path']}"
        if interactive_confirm and confirm and not confirm("edit", args):
            return "用户取消了文件修改"

        old = args.get("old_string", "")
        new = args.get("new_string", "")
        if args.get("append"):
            with open(path, encoding="utf-8", errors="replace") as f:
                content = f.read()
            backed_up = bool(snapshot_manager and snapshot_manager.backup_before_edit(path))
            with open(path, "a", encoding="utf-8") as f:
                f.write(new if not new.startswith("\n") else new)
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
        guard_rel = _guard_rel(path)
        if guard_rel is not None and any(
            seg in guard_rel.split(os.sep) for seg in protected_substrings if seg in guard_rel
        ):
            return f"该路径位于受保护区域，禁止写入: {args['path']}"
        ext = os.path.splitext(path)[1].lower()
        if ext and ext not in editable_exts:
            return f"禁止创建此类型文件（{ext}）。可创建类型: {', '.join(editable_exts)}"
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
        """沉淀一条经验到记忆库：topic 为话题关键词，content 为要记录的内容。

        quiz-wrong-* 话题走用户层错题本（ADR #19 跨导师共享）——模型侧 API 不变，
        只是落盘位置从导师层 L2 改到用户层 wrong/。
        """
        topic = args["topic"]
        content = args["content"]
        if topic.startswith("quiz-wrong-") and learner_store:
            path = learner_store.append_wrong(topic[len("quiz-wrong-"):], content)
            return f"已沉淀错题: {os.path.relpath(path, root)}"
        if not memory_store:
            return "记忆功能未启用"
        if args.get("overwrite"):
            path = memory_store.save(topic, content, append=False)
        else:
            path = memory_store.save(topic, content, append=True)
        return f"已保存记忆: {os.path.relpath(path, root)}"

    def quiz_start(args: dict[str, Any]) -> str:
        """从 RAG 知识库或项目源码生成结构化测验，并持久化会话状态。"""
        import json as _json
        import time as _time

        topic = args["topic"]
        count = int(args.get("count", 5))
        source = args.get("source", "rag")
        if source == "rag" and rag_kb:
            hits = rag_kb.search(topic, top_k=max(count * 2, 8))
            if not hits:
                return f"RAG 知识库中未找到与「{topic}」相关的内容。"
            context = "\n\n".join(
                f"【{h.section}】\n{h.text[:800]}" for h in hits
            )
            source_label = f"RAG 知识库（{', '.join(h.section for h in hits[:5])}）"
        elif source == "code":
            return "代码出题暂未实现，请先用 source=rag。"
        else:
            return "缺少出题素材。"
        # 持久化测验会话：防止对话裁剪后状态丢失
        session = {
            "topic": topic,
            "source": source_label,
            "count": count,
            "context": context[:3000],
            "questions": [],
            "answers": [],
            "current": 0,
            "status": "active",
            "started_at": _time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        if learner_store:
            session_path = learner_store.quiz_session_path
            try:
                with open(session_path, "w", encoding="utf-8") as f:
                    _json.dump(session, f, ensure_ascii=False, indent=2)
            except OSError:
                pass
        return (
            f"[quiz-context]\n"
            f"主题: {topic} | 来源: {source_label} | 题目数: {count}\n\n"
            f"{context}\n\n"
            f"[quiz-instruction]\n"
            f"请基于以上素材生成 {count} 道结构化题目，覆盖「基础→进阶→挑战」三梯度。\n"
            f"题型按难度分配：基础=选择题、进阶=填空题、挑战=简答题。\n"
            f"每道题用 JSON 格式输出：\n"
            f'{{"qid":"q-1","qtype":"choice|fill|short","topic":"主题","difficulty":1-5,'
            f'"question":"题目","options":["A","B","C","D"],"answer":"正确答案","explanation":"解析"}}\n'
            f"每出一题后等待学生作答（学生用 quiz_answer 提交答案），不要一次出完。"
            f"出题结束请明确说「开始答题」。"
        )

    def quiz_answer(args: dict[str, Any]) -> str:
        """提交当前测验题的答案，持久化答题记录。"""
        import json as _json
        import time as _time

        answer = args["answer"]
        session_info = ""
        if learner_store:
            session_path = learner_store.quiz_session_path
            if os.path.isfile(session_path):
                try:
                    with open(session_path, encoding="utf-8") as f:
                        session = _json.load(f)
                    session["answers"].append({
                        "answer": answer[:500],
                        "ts": _time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "question_index": session["current"],
                    })
                    session["current"] += 1
                    total = session["count"]
                    current = session["current"]
                    with open(session_path, "w", encoding="utf-8") as f:
                        _json.dump(session, f, ensure_ascii=False, indent=2)
                    session_info = f"（答题进度: {current}/{total}）"
                except (OSError, json.JSONDecodeError):
                    pass
        return (
            f"[quiz-answer] 学生答案已提交 {session_info}\n"
            f"学生回答: {answer[:500]}\n"
            "1. 对照上一题的正确答案判定对错\n"
            "2. 给出详细解析（对在哪 / 错在哪）\n"
            "3. 如果答错，把这道题 + 正确答案 + 错误分析用 memory_save 沉淀到「quiz-wrong-<话题>」\n"
            "4. 推进到下一题，或全部答完后给出总结报告（正确率 / 薄弱环节 / 建议）\n"
            "5. 如果全部答完，用 learning_path(action='update') 更新当前学习路径节点状态"
        )

    def quiz_review(args: dict[str, Any]) -> str:
        """艾宾浩斯间隔重复：从用户层错题本找出到期的错题，推送给学生复测（ADR #19 跨导师共享）。"""
        import json as _json
        import os as _os
        import time as _time
        import re as _re

        if learner_store is None:
            return "学员档案未启用，无法进行错题复习。"

        state: dict[str, dict] = learner_store.load_json("quiz-review-state.json") or {}

        now = _time.time()
        action = args.get("action", "check")

        # ── complete: 标记复习完成 ──
        if action == "complete":
            topic = args.get("topic", "").strip()
            if topic:
                # 状态键归一化：check 分支按裸主题名读写，前缀会造成两套键、复习间隔永不推进
                topic = topic[len("quiz-wrong-"):] if topic.startswith("quiz-wrong-") else topic
                info = state.get(topic, {})
                info["review_count"] = int(info.get("review_count", 0)) + 1
                info["last_review"] = _time.strftime("%Y-%m-%dT%H:%M:%S")
                state[topic] = info
                reviewed_count = info["review_count"]
            else:
                # 批量完成所有到期专题
                reviewed_count = 0
                wrong_topics = learner_store.wrong_topics()
                for t in wrong_topics:
                    content = learner_store.read_wrong(t)
                    if not content.strip():
                        continue
                    last_ts = learner_store.wrong_mtime(t)
                    info = state.get(t, {"review_count": 0, "last_review": ""})
                    review_count = int(info.get("review_count", 0))
                    INTERVALS = [86400, 259200, 604800, 2592000]
                    interval = INTERVALS[min(review_count, len(INTERVALS) - 1)]
                    if now - last_ts >= interval:
                        info["review_count"] = review_count + 1
                        info["last_review"] = _time.strftime("%Y-%m-%dT%H:%M:%S")
                        state[t] = info
                        reviewed_count += 1
            learner_store.save_json("quiz-review-state.json", state)
            return (
                f"✅ 错题复习状态已更新（{reviewed_count} 个专题）。"
                f"下次复习间隔: 第{info.get('review_count',1)}轮"
                if topic else f"✅ 批量更新完成（{reviewed_count} 个专题）。"
            )

        # ── check: 查找到期错题 ──
        INTERVALS = [86400, 259200, 604800, 2592000]
        wrong_topics = learner_store.wrong_topics()
        if not wrong_topics:
            return "📭 暂无已沉淀的错题。先做几次测验，答错的题目会自动沉淀到错题本。"

        due: list[dict] = []
        all_count = 0
        for topic_name in wrong_topics:
            content = learner_store.read_wrong(topic_name)
            if not content.strip():
                continue
            blocks = _re.split(r"\n## \d{4}-\d{2}-\d{2} \d{2}:\d{2}\n", content)
            actual_blocks = [b.strip() for b in blocks if b.strip() and not b.strip().startswith("# ")]
            block_count = len(actual_blocks) if actual_blocks else 1

            info = state.get(topic_name, {})
            review_count = int(info.get("review_count", 0))
            last_review = info.get("last_review", "")
            if not last_review:
                last_ts = learner_store.wrong_mtime(topic_name)
                last_review = _time.strftime("%Y-%m-%dT%H:%M:%S", _time.localtime(last_ts)) if last_ts else _time.strftime("%Y-%m-%dT%H:%M:%S")
                info["last_review"] = last_review
                state.setdefault(topic_name, info)

            if review_count >= len(INTERVALS):
                interval = INTERVALS[-1]
            else:
                interval = INTERVALS[review_count]

            try:
                last_ts = _time.mktime(_time.strptime(last_review[:19], "%Y-%m-%dT%H:%M:%S"))
            except ValueError:
                last_ts = 0

            due_seconds = now - last_ts
            if due_seconds >= interval:
                due.append({
                    "topic": topic_name,
                    "count": block_count,
                    "review_count": review_count,
                    "next_level": review_count + 1,
                    "hours_ago": round(due_seconds / 3600, 1),
                })
            all_count += block_count
        learner_store.save_json("quiz-review-state.json", state)

        if not due:
            return (
                f"📚 共有 {len(wrong_topics)} 个错题专题（{all_count} 道错题），"
                f"当前没有到期的复习任务。最近沉淀的题目还需要更多时间消化。\n"
                "可以主动用 quiz_start 开启新测验，或继续学习新内容。"
            )

        due.sort(key=lambda x: -x["hours_ago"])

        lines = [f"📋 **到期错题复习** — 共 {len(due)} 个专题需要复测\n"]
        lines.append("| 专题 | 错题数 | 已复习 | 距上次 |")
        lines.append("|------|--------|--------|--------|")
        for d in due:
            topic_label = d["topic"].replace("quiz-wrong-", "")
            lines.append(f"| {topic_label} | {d['count']} | {d['review_count']} 次 | {d['hours_ago']:.0f}h 前 |")
        lines.append("")

        lines.append("**指令**:")
        lines.append("1. 按上表顺序逐专题复测，每个专题从记忆库随机抽 1-2 道原错题重新提问")
        lines.append("2. 学生答对 → 出下一题；学生答错 → 再解析一遍")
        lines.append("3. 全部复测完成后调用 quiz_review(action='complete', topic='<专题>') 更新间隔")
        lines.append("")

        return "\n".join(lines)

    def learning_path(args: dict[str, Any]) -> str:
        """生成或查看知识驱动的学习路径，状态持久化到 learning-path.json。"""
        import json as _json
        import time as _time

        action = args.get("action", "view")
        topic = args.get("topic", "")
        if not rag_kb:
            return "RAG 知识库未启用，无法构建学习路径。"
        tree: dict[str, list[str]] = {}
        seen: set[str] = set()
        for c in rag_kb.chunks:
            parts = c.section.split("#")
            if len(parts) < 2:
                continue
            chapter = parts[0].replace(".md", "")
            section = parts[1].strip()
            key = f"{chapter}#{section}"
            if key not in seen:
                seen.add(key)
                tree.setdefault(chapter, []).append(section)
        if not tree:
            return "无法从知识库提取章节结构。请先在 RAG/ 目录放入教学文档。"
        # 读取持久化状态（用户层学情，ADR #19：跨导师共享学习进度）
        statuses: dict[str, str] = {}
        if learner_store:
            data = learner_store.load_json("learning-path.json")
            if data:
                statuses = data.get("nodes", {})
        if action == "update":
            if not topic:
                return "update 操作需要 topic 参数指定知识点名称。"
            statuses[topic] = args.get("status", "mastered")
            if learner_store:
                learner_store.save_json(
                    "learning-path.json",
                    {"nodes": statuses, "updated_at": _time.strftime("%Y-%m-%dT%H:%M:%S")},
                )
            return f"✅ 已更新学习路径: {topic} → {statuses[topic]}"
        if action == "view" or action == "plan":
            icon_map = {"mastered": "✅", "learning": "🟡", "not_started": "⏳"}
            lines: list[str] = []
            for ch, sections in tree.items():
                lines.append(f"\n## {ch}")
                for s in sections:
                    node_id = f"{ch}#{s}"
                    st = statuses.get(s, statuses.get(node_id, "not_started"))
                    icon = icon_map.get(st, "⬜")
                    lines.append(f"  {icon} {s}")
            header = "📚 学习路径:\n" if action == "view" else f"📖 到达「{topic}」的学习路径:\n"
            return header + "\n".join(lines)
        return "action 仅支持 view / plan / update"

    def rag_search(args: dict[str, Any]) -> str:
        """从 RAG 知识库（大模型教程第 6 章）检索相关片段，返回带来源章节的上下文。"""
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

    def ask_user(args: dict[str, Any]) -> str:
        """向学生提问（带可选答案），等待交互式作答。

        question: 问题文本 | options: 选项列表 | multi: 是否多选（默认 false）
        correct: 正确选项列表（须与 options 中对应选项的完整文本一致）——提供后机械判定
        对错并输出 outcome 信号（教学链路据此分流）；不提供则不判定（信号缺失不撒谎）。
        allow_skip: 是否允许跳过（默认 true）。
        """
        question = args.get("question", "")
        options = args.get("options", [])
        correct = args.get("correct")
        multi = bool(args.get("multi", False))
        allow_skip = bool(args.get("allow_skip", True))
        if not question:
            return "参数错误: question 不能为空"
        if not isinstance(options, list) or len(options) == 0:
            return "参数错误: options 不能为空且必须是数组"
        if correct is not None and (
            not isinstance(correct, list) or not all(isinstance(c, str) for c in correct)
        ):
            return "参数错误: correct 应为字符串数组（与 options 中的选项文本一致）"
        if ask_callback is None:
            lines = [f"问题: {question}", ""]
            for opt in options:
                lines.append(f"  {opt}")
            if allow_skip:
                lines.append("  (输入 'skip' 跳过)")
            lines.append("\n请在聊天中直接回复选项（如 A、B）或输入 'skip' 跳过:")
            return "\n".join(lines)
        result = ask_callback(question, options, multi, allow_skip)
        if result.get("skipped"):
            return (
                "[ask-result]\n"
                "学生选择跳过。请尊重选择，给一个简短提示后继续下一个知识点。\n"
                "[outcome:skip]"
            )
        answer = result.get("answer", "")
        if not correct:
            # 未声明正确选项：不判定对错，不输出 outcome（链路不据此分流——信号缺失不撒谎）
            return (
                f"[ask-result]\n"
                f"学生选择: {answer}\n"
                f"原题: {question}\n"
                f"（本题未声明正确选项，未判定对错）请结合学生作答给出解析并推进教学。"
            )
        # 机械判定（v2.16 教学链路 outcome 信号）：判定规则=数据（correct 参数），
        # 判定机制=整串匹配——选项文本含中文逗号不再被切碎（2026-08-18 修复：
        # 旧实现把整个 options 当正确集 + re.split 切碎答案 → outcome 与真实对错无关）。
        # 单选=答案整串命中正确项；多选=前端按换行拼接所选选项（选项为单行文本，\n 无歧义），
        # 逐行整串匹配且要求正确项全覆盖（部分作答判 wrong——判定必须确定，不做部分得分）。
        correct_set = {str(c).strip().lower() for c in correct if str(c).strip()}
        ans = str(answer).strip().lower()
        if multi:
            lines = [l.strip() for l in re.split(r"[\r\n]+", ans) if l.strip()]
            outcome = "correct" if (
                lines
                and all(l in correct_set for l in lines)
                and all(c in lines for c in correct_set)
            ) else "wrong"
        else:
            outcome = "correct" if ans in correct_set else "wrong"
        return (
            f"[ask-result]\n"
            f"学生选择: {answer}\n"
            f"原题: {question}\n"
            f"正确选项: {json.dumps(correct, ensure_ascii=False)}\n"
            f"机械判定: 学生答案{'匹配' if outcome == 'correct' else '不匹配'}正确选项。"
            f"请给解析并推进教学。多选需逐个选项核查。\n"
            f"[outcome:{outcome}]"
        )

    def todo_write(args: dict[str, Any]) -> str:
        """更新结构化任务清单。每项包含 content（描述）和 status（pending/doing/done/skipped）。

        适用场景：problem decomposition / learning path / quiz progress / code change checklist。
        每次调用完整替换清单（合并旧清单请在调用前自行整理）。
        """
        todos = args.get("todos", [])
        if not isinstance(todos, list):
            return "参数错误: todos 应为数组"
        if todo_list is None:
            return "任务清单未启用"
        items = todo_list.update(todos)
        return json.dumps(items, ensure_ascii=False)

    def english_quiz(args: dict[str, Any]) -> str:
        """英语课标出题入口：程序化校验参数（年级/知识点超纲），返回出题基准块。

        实现与基准在 teaching/english.py（core 不携带学科知识）；
        本工具只负责把配置注入的 english_grades 交给领域模块。
        """
        return english_quiz_handler(english_grades, args)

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
            "可创建类型: .py/.yaml/.yml/.md/.txt/.json。",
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
        ),
        Tool(
            name="memory_save",
            description="沉淀一条经验到记忆库：当解决了一个有价值的报错/坑/案例时调用，"
            "供以后同类问题复用。topic 为话题关键词（如 dpo-rejected），content 为完整经验。",
            parameters={
                "topic": {"type": "string", "description": "话题关键词"},
                "content": {"type": "string", "description": "要记录的经验内容"},
                "overwrite": {"type": "boolean", "description": "true 时覆盖同话题旧内容", "optional": True},
            },
            handler=memory_save,
        ),
        Tool(
            name="ask_user",
            description="【必用】向学生出选择题/判断题时调用此工具，呈现可点击的选项卡片。"
            "严禁以纯文本形式输出 A/B/C/D 选项让学生手动输入——必须用本工具。"
            "学生点击选项后结果回传给 agent，据此判定对错、给解析。"
            "若题目有明确正确答案，必须在 correct 参数给出正确选项的完整文本（与 options 一致）"
            "——系统据此机械判定对错并输出 outcome 信号（教学链路靠它分流：答对/答错走不同环节）。",
            parameters={
                "question": {"type": "string", "description": "问题文本，如「Transformer 的 Q、K、V 代表什么？」"},
                "options": {
                    "type": "array",
                    "description": "选项列表，如 ['A. Query, Key, Value', 'B. Queue, Kernel, Vector']",
                    "items": {"type": "string"},
                },
                "correct": {
                    "type": "array",
                    "description": "正确选项列表：必须与 options 中对应选项的完整文本逐字一致。"
                    "提供后系统机械判定学生答案对错并输出 outcome 信号；不提供则不判定（仅回传答案）。",
                    "items": {"type": "string"},
                    "optional": True,
                },
                "multi": {"type": "boolean", "description": "是否多选（默认 false）", "optional": True},
                "allow_skip": {"type": "boolean", "description": "是否允许跳过（默认 true）", "optional": True},
            },
            handler=ask_user,
            readonly=True,
        ),
        Tool(
            name="todo_write",
            description="更新结构化任务清单（覆盖式）。每项 content 描述、status 状态。"
            "适用：拆解问题后列出分步计划、学习路径里程碑、测验进度、代码修改清单。"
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
        ),
        Tool(
            name="quiz_start",
            description="基于 RAG 知识库或项目源码生成结构化测验。"
            "参数 topic 为主题关键词（如 'Transformer'），count 为题目数（默认 5），source 为 rag 或 code。"
            "生成后系统自动推进答题流程，学生逐题作答。",
            parameters={
                "topic": {"type": "string", "description": "测验主题关键词"},
                "count": {"type": "integer", "description": "题目数量（默认 5）", "optional": True},
                "source": {"type": "string", "description": "出题素材来源: rag（知识库）或 code（源码）", "optional": True},
            },
            handler=quiz_start,
        ),
        Tool(
            name="quiz_answer",
            description="提交当前测验题的答案。系统自动判定对错、给出解析，错题自动沉淀到记忆库。"
            "全部答完后输出总结报告（正确率 / 薄弱环节）。",
            parameters={
                "answer": {"type": "string", "description": "学生的答案"},
            },
            handler=quiz_answer,
        ),
        Tool(
            name="quiz_review",
            description="艾宾浩斯间隔重复复习：从记忆库读取已沉淀错题，检查哪些需要复测，"
            "返回到期列表。action='check'（默认）查看到期列表；action='complete' 标记复习完成并更新间隔。",
            parameters={
                "action": {"type": "string", "description": "check（查看到期列表）或 complete（标记完成）", "optional": True},
                "topic": {"type": "string", "description": "完成复习的专题名（action=complete 时可指定，不指定则批量更新全部到期专题）", "optional": True},
            },
            handler=quiz_review,
            readonly=True,
        ),
        Tool(
            name="learning_path",
            description="从 RAG 知识库章节结构生成学习路径。action='view' 查看章节索引，"
            "'plan' 规划到达某话题的路径，'update' 更新知识点掌握状态。",
            parameters={
                "action": {"type": "string", "description": "view / plan / update"},
                "topic": {"type": "string", "description": "目标话题（plan/update 时必填）", "optional": True},
            },
            handler=learning_path,
            readonly=True,
        ),
        Tool(
            name="math_calc",
            description="数学精确计算（sympy）：expression 为表达式/方程，operation 可选 "
            "simplify（默认）/ solve / evalf / integrate / diff / factor / expand / limit。"
            "方程如 'x**2 = 4'，表达式如 'sqrt(8)'。教学每一行计算都必须调用本工具，严禁心算。",
            parameters={
                "expression": {"type": "string", "description": "表达式或方程，如 '2*x + 3 = 11' 或 'sqrt(8)'"},
                "operation": {"type": "string", "description": "simplify/solve/evalf/integrate/diff/factor/expand/limit（可选）", "optional": True},
                "at": {"type": "string", "description": "limit 的趋近点（可选，默认 0）", "optional": True},
            },
            handler=math_calc,
            readonly=True,
        ),
        Tool(
            name="math_verify",
            description="验证数学答案：给 expected（期望值）直接比较；或给 problem（原方程）"
            "回代判定。学生答案经此工具确认无误后再判定对错，避免模型主观判断出错。",
            parameters={
                "problem": {"type": "string", "description": "原题目/方程，如 'x**2 = 4'（可选）", "optional": True},
                "expected": {"type": "string", "description": "期望答案（可选，与 problem 二选一）", "optional": True},
                "answer": {"type": "string", "description": "学生的答案"},
            },
            handler=math_verify,
            readonly=True,
        ),
        Tool(
            name="math_problem",
            description="按模板生成数学题并预生成标准答案与解析。kind 可选 "
            "linear（一元一次）/ quadratic（一元二次）/ fraction（分数化简）/ percent（百分数）/ "
            "arithmetic（四则运算）。答案由程序算出，保证正确。出题必须用它，不要自己编题。",
            parameters={
                "kind": {"type": "string", "description": "linear/quadratic/fraction/percent/arithmetic"},
                "level": {"type": "string", "description": "junior（简单）/senior（复杂），可选", "optional": True},
            },
            handler=math_problem,
            readonly=True,
        ),
        Tool(
            name="chinese_quiz",
            description="语文字词程序化出题（五年级多音字/形近字/易错成语）。从受控题库抽题，"
            "返回题干与选项（不含标准答案）。出语文题必须用它，严禁自己编题——"
            "你自己编的字词题曾连续出错（选项全对、答案自相矛盾）。",
            parameters={
                "kind": {"type": "string", "description": "题型: polyphone（多音字）/ lookalike（形近字）/ idiom（易错成语）/ all（混合，可选，默认 all）", "optional": True},
                "count": {"type": "integer", "description": "一次抽题数（默认 1，最多 5）", "optional": True},
            },
            handler=chinese_quiz,
            readonly=True,
        ),
        Tool(
            name="chinese_verify",
            description="语文字词程序化判题：按题目 id 从题库取标准答案比对学生的选择，"
            "返回判定、标准答案与解析。判题必须用它，严禁自己判定对错——你的判定历史上错过。",
            parameters={
                "id": {"type": "string", "description": "题目 id（chinese_quiz 返回的编号，如 poly-001）"},
                "answer": {"type": "string", "description": "学生的选择（选项原文或字母 A/B/C/D）"},
            },
            handler=chinese_verify,
            readonly=True,
        ),
        Tool(
            name="english_quiz",
            description="英语课标出题入口（小学 3-6 年级）：程序化校验年级/知识点是否超纲，"
            "返回本年级词汇/语法基准与出题规范。出英语题必须先调用本工具获取基准，"
            "再按返回指令生成纯 JSON 题目——严禁跳过本工具自行编题、严禁超纲词汇语法。",
            parameters={
                "grade": {"type": "integer", "description": "年级（3-6）"},
                "knowledge_points": {
                    "type": "array",
                    "description": "知识点列表，如 ['一般过去时','动词过去式']",
                    "items": {"type": "string"},
                },
                "textbook_version": {"type": "string", "description": "教材版本：人教版/外研版（可选，默认人教版）", "optional": True},
                "question_type": {"type": "string", "description": "题型：single_choice/fill_blank/reading_comprehension（可选，默认 single_choice）", "optional": True},
                "count": {"type": "integer", "description": "题量（可选，默认 5，1-10）", "optional": True},
            },
            handler=english_quiz,
            readonly=True,
        ),
        Tool(
            name="read_upload",
            description="读取用户上传的附件全文（PDF/MD/PY/TXT 等已提取为文本，v2.13）。"
            "参数 file_id 来自对话中的 [附件 xxx] 标记。附件与项目根无关，可随时读取；"
            "对话里只注入截断预览，需要全文/后文时必须调用本工具。",
            parameters={
                "file_id": {"type": "string", "description": "附件 id（对话中 [附件 xxx] 标记里的 xxx）"},
            },
            handler=lambda args: read_upload_handler(uploads_dir, args),
            readonly=True,
        ),
        Tool(
            name="code_run",
            description="程序化执行学生 Python 代码并返回真实输出/错误行号（编程教学的判题基准）。"
            "讲解任何代码片段前必须先用本工具跑一遍拿真实结果——严禁读代码猜输出"
            "（LLM 读代码讲错是高频事故）。expected 提供时自动对照判定。",
            parameters={
                "code": {"type": "string", "description": "学生代码（Python）"},
                "language": {"type": "string", "description": "语言（仅 python，可选）", "optional": True},
                "input": {"type": "string", "description": "stdin 输入（可选）", "optional": True},
                "expected": {"type": "string", "description": "期望输出（可选，提供则程序化判定）", "optional": True},
                "timeout": {"type": "integer", "description": "超时秒数（可选，默认 5，1-15）", "optional": True},
            },
            handler=code_run_handler,
            readonly=True,
        ),
        Tool(
            name="code_quiz",
            description="编程程序化出题（Python 输出题）：模板随机参数生成代码题目，"
            "标准答案由真实执行生成（零错误，不靠 LLM 心算）。出编程输出题必须用它，严禁自编。"
            "kind: loop/conditional/list/slice/all。",
            parameters={
                "kind": {"type": "string", "description": "题型: loop/conditional/list/slice/all（可选，默认 all）", "optional": True},
                "count": {"type": "integer", "description": "题目数（可选，默认 1，1-5）", "optional": True},
            },
            handler=code_quiz_handler,
            readonly=True,
        ),
        Tool(
            name="render",
            description="赫尔墨斯速写：执行 matplotlib/cv2 绘图代码并把生成的图像展示给学生（v2.15）。"
            "数学函数图像、物理曲线、科学可视化、编程数据图、OpenCV 图像处理演示都用它——"
            "讲解图像类内容必须实际画出来，严禁凭空描述图形。"
            "image_path 提供教学项目内图片（服务端校验），以变量 img（cv2 BGR 数组）注入代码；"
            "code 留空 + image_path = 直接展示图片。图像生成后自动显示在聊天里，"
            "你的回复直接对着图讲解即可，无需在正文重复粘贴图片链接。"
            "仅接受纯绘图/图像处理代码（matplotlib/numpy/pandas/scipy/cv2 计算 API），"
            "不允许文件读写、网络、子进程、GUI 窗口、摄像头与系统调用（含 cv2.imread/imwrite/imshow）。",
            parameters={
                "code": {"type": "string", "description": "matplotlib/cv2 绘图代码（Python，无需 plt.savefig，自动保存；image_path 提供时可省略）", "optional": True},
                "image_path": {"type": "string", "description": "教学项目内的图片路径（如 image/tamamonomae1.png，可选；提供则以 img 变量注入）", "optional": True},
                "timeout": {"type": "integer", "description": "超时秒数（可选，默认 15，1-20）", "optional": True},
            },
            handler=lambda args: render_handler(args, generated_dir=generated_dir, project_root=root),
            readonly=True,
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
