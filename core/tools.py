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
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from .path_scope import validate_command_paths
from .safety import SafetyPolicy, _cmd_tokens, run_command

MAX_READ_LINES = 2000
MAX_GREP_MATCHES = 40

# 受控语文题库（五年级字词）：程序化出题/判题的权威数据源。
# LLM 只当「念题人」：出题和判题都不依赖模型自己的知识（数学已用 math_* 工具验证此模式）。
_CHINESE_BANK_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "chinese_words.json")
_CHINESE_KIND_LABEL = {"polyphone": "多音字", "lookalike": "形近字", "idiom": "易错成语"}
_CHINESE_KINDS = tuple(_CHINESE_KIND_LABEL)


# ═══════════════════════════════════════════════════════════════════════
# 数学计算 — sympy 精确运算（治 LLM 心算必错）
# 模型不可信任的算术/方程/微积分，一律通过此模块做确定性计算。
# ═══════════════════════════════════════════════════════════════════════

def _sympy():
    """延迟导入 sympy：只有真正用到数学工具才加载。"""
    try:
        import sympy
    except ImportError as e:
        raise RuntimeError("缺少 sympy，无法进行数学计算。请先 `pip install sympy`。") from e
    return sympy


def _to_sympy_expr(text: str):
    """把用户/模型给出的数学文本解析为 sympy 表达式。

    允许定义变量（如 'x=3'）、方程（'x**2=4'）与普通表达式。
    非零自由度方程返回 (lhs-rhs, symbols)，求解时统一走 solve。
    """
    sp = _sympy()
    text = text.strip()
    if "=" in text and not text.startswith("="):
        lhs_s, rhs_s = text.split("=", 1)
        lhs = sp.sympify(lhs_s)
        rhs = sp.sympify(rhs_s)
        return lhs - rhs
    return sp.sympify(text)


def _math_solve(sp, expr):
    """解方程/方程组；解不出（不等式等）时回退数值。返回 (ok, result)。"""
    symbols = sorted(expr.free_symbols, key=lambda s: s.name)
    if not symbols:
        return True, str(expr)
    try:
        if len(symbols) == 1:
            sol = sp.solve(expr, symbols[0])
            return True, "; ".join(str(s) for s in sol) or "无解"
        sol = sp.solve(expr, symbols, dict=True)
        if sol:
            return True, "; ".join(str(d) for d in sol)
        return True, "无解"
    except Exception as e:  # noqa: BLE001 - 数值回退
        try:
            return True, str(sp.nsolve(expr, symbols[0], tol=1e-10))
        except Exception:  # noqa: BLE001
            return False, f"无法求解: {e}"


def math_calc(args: dict[str, Any]) -> str:
    """sympy 精确计算：表达式求值 / 方程求解 / 微积分 / 化简 / 数值化。"""
    try:
        sp = _sympy()
    except RuntimeError as e:
        return f"[math-error] {e}（请先 pip install sympy）"
    expression = args.get("expression", "").strip()
    operation = args.get("operation", "simplify")
    if not expression:
        return "参数错误: 缺少 expression"
    try:
        expr = _to_sympy_expr(expression)
        if operation in ("solve", "equation"):
            ok, res = _math_solve(sp, expr)
            return f"[math] {expression} 的解: {res}" if ok else res
        if operation == "evalf":
            val = expr.evalf()
            return f"[math] {expression} = {val}"
        if operation == "integrate":
            res = sp.integrate(expr)
            return f"[math] ∫({expression}) dx = {res}"
        if operation == "diff":
            symbols = sorted(expr.free_symbols, key=lambda s: s.name)
            var = sp.Symbol("x") if "x" in {s.name for s in symbols} else (symbols[0] if symbols else sp.Symbol("x"))
            res = sp.diff(expr, var)
            return f"[math] d/d{var}({expression}) = {res}"
        if operation == "factor":
            return f"[math] factor({expression}) = {sp.factor(expr)}"
        if operation == "expand":
            return f"[math] expand({expression}) = {sp.expand(expr)}"
        if operation == "limit":
            symbols = sorted(expr.free_symbols, key=lambda s: s.name)
            var = sp.Symbol("x") if "x" in {s.name for s in symbols} else (symbols[0] if symbols else sp.Symbol("x"))
            at = args.get("at", "0")
            pt = sp.sympify(at) if at not in ("inf", "-inf") else sp.oo if at == "inf" else -sp.oo
            return f"[math] lim({expression}, {var}→{at}) = {sp.limit(expr, var, pt)}"
        # 默认 simplify：始终保留精确形式（分数/根式），需要小数显式用 evalf
        res = sp.simplify(expr)
        return f"[math] {expression} = {res}"
    except Exception as e:  # noqa: BLE001
        return f"[math-error] 无法计算: {e}"


def math_verify(args: dict[str, Any]) -> str:
    """验证答案：给定题目/期望值与学生的答案，回代判定对错。"""
    try:
        sp = _sympy()
    except RuntimeError as e:
        return f"[verify-error] {e}（请先 pip install sympy）"
    problem = args.get("problem", "").strip()
    answer = args.get("answer", "").strip()
    if not answer:
        return "参数错误: 缺少 answer"
    try:
        # 情况1：期望值已知（expression 提供）→ 直接比较
        expected_expr = args.get("expected")
        if expected_expr:
            exp_v = sp.sympify(expected_expr)
            ans_v = sp.sympify(answer)
            diff = sp.simplify(exp_v - ans_v)
            if diff == 0:
                return "[verify] 正确（数值与期望一致）"
            return f"[verify-fail] 不正确。期望 {exp_v}，你的答案 {ans_v}，差值 {diff}"
        # 情况2：有方程 → 回代验证
        if problem:
            expr = _to_sympy_expr(problem)
            symbols = sorted(expr.free_symbols, key=lambda s: s.name)
            if symbols:
                ans_sym = sp.sympify(answer)
                subs_expr = expr.subs({symbols[0]: ans_sym})
                if sp.simplify(subs_expr) == 0:
                    return "[verify] 正确（回代后方程成立）"
                return f"[verify-fail] 回代后方程不成立（代入得 {sp.simplify(subs_expr)}，应为 0）"
        # 情况3：只有答案 → 求值展示
        val = sp.sympify(answer).evalf()
        return f"[verify] 数值化结果: {answer} = {val}"
    except Exception as e:  # noqa: BLE001
        return f"[verify-error] 验证异常: {e}"


def math_problem(args: dict[str, Any]) -> str:
    """模板出题 + 程序化预生成答案：保证题目可解、答案正确（不依赖模型心算）。"""
    try:
        sp = _sympy()
    except RuntimeError as e:
        return f"[math-error] {e}（请先 pip install sympy）"
    import random

    kind = args.get("kind", "linear")
    level = args.get("level", "junior")
    x = sp.Symbol("x")

    if kind == "linear":
        a = random.randint(1, 9) if level == "junior" else random.randint(2, 20)
        b = random.randint(1, 9)
        c = random.randint(1, 30)
        # ax + b = c → x = (c-b)/a，保证整除才可出题
        if (c - b) % a != 0:
            return math_problem({"kind": kind, "level": level})
        root = sp.Rational(c - b, a)
        statement = f"解方程 {a}x + {b} = {c}"
        solution = f"x = {a}x = {c} - {b} = {c - b} → x = {c - b} ÷ {a} = {root}"
        return f"【题目】{statement}\n【标准答案】x = {root}\n【解析】{solution}"
    if kind == "quadratic":
        r1, r2 = random.randint(1, 9), random.randint(1, 9)
        if r1 == r2:
            r2 += 1
        a = random.randint(1, 3)
        b, c = -(r1 + r2) * a, r1 * r2 * a
        statement = f"解方程 {a}x² {'+ ' if b >= 0 else '- '}{abs(b)}x {'+ ' if c >= 0 else '- '}{abs(c)} = 0"
        roots = sorted(sp.solve(a * x ** 2 + b * x + c, x))
        return f"【题目】{statement}\n【标准答案】x = {' 或 '.join(str(r) for r in roots)}\n【解析】因式分解: {a}(x-{r1})(x-{r2}) = 0"
    if kind == "fraction":
        n = random.randint(1, 9)
        d = random.randint(2, 9)
        f = sp.Rational(n, d)
        return f"【题目】化简分数 {n}/{d}\n【标准答案】{f}\n【解析】分子分母约去最大公约数 {sp.gcd(n, d)}"
    if kind == "percent":
        base = random.randint(20, 500)
        pct = random.randint(5, 90)
        val = sp.Rational(base * pct, 100)
        return f"【题目】求 {base} 的 {pct}%\n【标准答案】{val}\n【解析】{base} × {pct}/100 = {base * pct} ÷ 100 = {val}"
    if kind == "arithmetic":
        a, b = random.randint(10, 999), random.randint(10, 999)
        op = random.choice(["+", "-", "×"])
        val = {"+": a + b, "-": a - b, "×": a * b}[op]
        return f"【题目】计算 {a} {op} {b}\n【标准答案】{val}\n【解析】{a} {op} {b} = {val}"
    return f"未知题型: {kind}（可选 linear/quadratic/fraction/percent/arithmetic）"


# ═══════════════════════════════════════════════════════════════════════
# 语文字词 — 受控题库出题/判题（治 LLM 自编题必错）
# LLM 出过「四个选项全对」「判错正确答案」的事故（第 5/7/8 题连续出错）。
# 数学靠 sympy 程序化出题治好了，语文照搬：题库程序化出题、程序化判题，
# 模型只是「念题人」——出题不靠模型知识，判题不靠模型判断。
# ═══════════════════════════════════════════════════════════════════════


def _load_chinese_bank() -> dict[str, Any]:
    """加载受控语文题库；损坏时抛 RuntimeError（由 handler 转为友好提示）。"""
    with open(_CHINESE_BANK_PATH, encoding="utf-8") as f:
        bank = json.load(f)
    items = bank.get("items")
    if not isinstance(items, list) or not items:
        raise RuntimeError("题库为空或格式非法")
    return bank


def _resolve_choice(answer: str, options: list[str]) -> str | None:
    """把学生答案解析为选项原文：支持选项原文或字母（A/B/C/D）。"""
    a = str(answer).strip()
    if len(a) == 1 and a.upper() in "ABCDEFGHIJ":
        idx = ord(a.upper()) - 65
        return options[idx] if 0 <= idx < len(options) else None
    if a in options:
        return a
    return None


# 进程内已出题 id 集合：避免同一会话反复抽到同一道题
_CHINESE_ASKED: set[str] = set()


def chinese_quiz(args: dict[str, Any]) -> str:
    """从受控题库程序化抽题。返回题干与选项，**不含标准答案**——答案只在 chinese_verify 判定时出现。"""
    kind = str(args.get("kind", "all")).strip() or "all"
    try:
        count = int(args.get("count", 1))
    except (TypeError, ValueError):
        count = 1  # 模型传非法值（如非数字）时钳回默认，不让工具调用报错
    count = max(1, min(count, 5))
    try:
        bank = _load_chinese_bank()
    except (OSError, json.JSONDecodeError, RuntimeError) as e:
        return f"语文题库加载失败: {e}"
    pool = [it for it in bank["items"] if kind == "all" or it.get("kind") == kind]
    if not pool:
        return f"题库中没有该类型题目。可用类型: polyphone（多音字）/ lookalike（形近字）/ idiom（易错成语）/ all"
    avail = [it for it in pool if it["id"] not in _CHINESE_ASKED]
    if not avail:
        _CHINESE_ASKED.clear()
        avail = pool
    picked = random.sample(avail, min(count, len(avail)))
    _CHINESE_ASKED.update(it["id"] for it in picked)
    parts = []
    for it in picked:
        parts.append(
            f"[题目 {it['id']} | {_CHINESE_KIND_LABEL.get(it['kind'], it['kind'])}]\n"
            f"{it['question']}\n"
            f"[选项] " + " / ".join(it["options"])
        )
    parts.append(
        "[指令] 一次只出上面一道题。用 ask_user 工具呈现选项让学生点击作答"
        "（选项原样使用，不要改动、不要自己加选项）。"
        "学生作答后必须调用 chinese_verify(id='<题目id>', answer='<学生选择>') 判定对错。"
        "严禁自己判定对错，严禁凭记忆补标准答案——你的判定历史上出过错。"
    )
    return "\n\n".join(parts)


def chinese_verify(args: dict[str, Any]) -> str:
    """程序化判题：按题目 id 从题库取标准答案比对，返回判定 + 解析。"""
    qid = str(args.get("id", "")).strip()
    answer = str(args.get("answer", "")).strip()
    if not qid:
        return "参数错误: 缺少 id（题目编号）"
    if not answer:
        return "参数错误: 缺少 answer（学生的选择）"
    try:
        bank = _load_chinese_bank()
    except (OSError, json.JSONDecodeError, RuntimeError) as e:
        return f"语文题库加载失败: {e}"
    item = next((it for it in bank["items"] if it["id"] == qid), None)
    if item is None:
        return f"未找到题目 {qid}。请核对 id（如 poly-001），或重新用 chinese_quiz 出题。"
    resolved = _resolve_choice(answer, item["options"])
    if resolved is None:
        return f"无法识别学生答案「{answer}」。请传入选项原文或字母（A/B/C/D）。"
    correct = resolved == item["answer"]
    verdict = "正确" if correct else "错误"
    tail = (
        "[指令] 表扬学生（一句话），把解析讲给学生听，然后用 chinese_quiz 继续出下一题。"
        if correct
        else "[指令] 先把解析讲给学生听；然后调用 memory_save 沉淀错题："
             "topic='quiz-wrong-语文-<知识点>'，content 记录题目、标准答案与解析。之后可继续出题。"
    )
    return f"[判定] {verdict}\n[标准答案] {item['answer']}\n[解析] {item['explanation']}\n{tail}"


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
) -> list[Tool]:
    root = os.path.abspath(project_root)
    policy = policy or SafetyPolicy()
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
        # 跳过隐藏目录、.git、大型缓存目录
        skip = {".git", ".pytest_cache", "__pycache__", ".venv", "node_modules", "checkpoints", "data"}
        for dirpath, dirnames, filenames in os.walk(search_root):
            dirnames[:] = [d for d in dirnames if d not in skip]
            for fn in filenames:
                if fn.endswith((".pyc", ".jpg", ".png", ".pt", ".npy")):
                    continue
                full = os.path.join(dirpath, fn)
                try:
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
        return "\n".join(results) if results else f"无匹配: {pattern}"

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
        timeout = int(args.get("timeout", 10))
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
        """沉淀一条经验到记忆库：topic 为话题关键词，content 为要记录的内容。"""
        if not memory_store:
            return "记忆功能未启用"
        topic = args["topic"]
        content = args["content"]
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
        if memory_store:
            session_path = os.path.join(memory_store.base, "quiz-session.json")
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
        if memory_store:
            session_path = os.path.join(memory_store.base, "quiz-session.json")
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
        """艾宾浩斯间隔重复：从记忆库找出到期的错题，推送给学生复测。"""
        import json as _json
        import os as _os
        import time as _time
        import re as _re

        if not memory_store:
            return "记忆库未启用，无法进行错题复习。"

        state_path = _os.path.join(memory_store.base, "quiz-review-state.json")
        state: dict[str, dict] = {}
        if _os.path.isfile(state_path):
            try:
                with open(state_path, encoding="utf-8") as f:
                    state = _json.load(f)
            except (_json.JSONDecodeError, OSError):
                state = {}

        now = _time.time()
        action = args.get("action", "check")

        # ── complete: 标记复习完成 ──
        if action == "complete":
            topic = args.get("topic", "").strip()
            if topic:
                full_topic = f"quiz-wrong-{topic}" if not topic.startswith("quiz-wrong-") else topic
                info = state.get(full_topic, {})
                info["review_count"] = int(info.get("review_count", 0)) + 1
                info["last_review"] = _time.strftime("%Y-%m-%dT%H:%M:%S")
                state[full_topic] = info
                reviewed_count = info["review_count"]
            else:
                # 批量完成所有到期专题
                reviewed_count = 0
                wrong_topics = [t for t in memory_store.topics() if t.startswith("quiz-wrong-")]
                for t in wrong_topics:
                    path = memory_store._topic_path(t)
                    content = memory_store._read(path) if _os.path.isfile(path) else ""
                    if not content.strip():
                        continue
                    try:
                        last_ts = _os.path.getmtime(path)
                    except OSError:
                        last_ts = 0
                    info = state.get(t, {"review_count": 0, "last_review": ""})
                    review_count = int(info.get("review_count", 0))
                    INTERVALS = [86400, 259200, 604800, 2592000]
                    interval = INTERVALS[min(review_count, len(INTERVALS) - 1)]
                    if now - last_ts >= interval:
                        info["review_count"] = review_count + 1
                        info["last_review"] = _time.strftime("%Y-%m-%dT%H:%M:%S")
                        state[t] = info
                        reviewed_count += 1
            with open(state_path, "w", encoding="utf-8") as f:
                _json.dump(state, f, ensure_ascii=False, indent=2)
            return (
                f"✅ 错题复习状态已更新（{reviewed_count} 个专题）。"
                f"下次复习间隔: 第{info.get('review_count',1)}轮"
                if topic else f"✅ 批量更新完成（{reviewed_count} 个专题）。"
            )

        # ── check: 查找到期错题 ──
        INTERVALS = [86400, 259200, 604800, 2592000]
        wrong_topics = [t for t in memory_store.topics() if t.startswith("quiz-wrong-")]
        if not wrong_topics:
            return "📭 暂无已沉淀的错题。先做几次测验，答错的题目会自动沉淀到记忆库。"

        due: list[dict] = []
        all_count = 0
        for topic_name in wrong_topics:
            path = memory_store._topic_path(topic_name)
            content = memory_store._read(path) if _os.path.isfile(path) else ""
            if not content.strip():
                continue
            blocks = _re.split(r"\n## \d{4}-\d{2}-\d{2} \d{2}:\d{2}\n", content)
            actual_blocks = [b.strip() for b in blocks if b.strip() and not b.strip().startswith("# ")]
            block_count = len(actual_blocks) if actual_blocks else 1

            info = state.get(topic_name, {})
            review_count = int(info.get("review_count", 0))
            last_review = info.get("last_review", "")
            if not last_review:
                try:
                    last_review = _time.strftime("%Y-%m-%dT%H:%M:%S", _time.localtime(_os.path.getmtime(path)))
                except OSError:
                    last_review = _time.strftime("%Y-%m-%dT%H:%M:%S")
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
        # 读取持久化状态
        statuses: dict[str, str] = {}
        if memory_store:
            state_path = os.path.join(memory_store.base, "learning-path.json")
            if os.path.isfile(state_path):
                try:
                    with open(state_path, encoding="utf-8") as f:
                        data = _json.load(f)
                    statuses = data.get("nodes", {})
                except (OSError, json.JSONDecodeError):
                    pass
        if action == "update":
            if not topic:
                return "update 操作需要 topic 参数指定知识点名称。"
            statuses[topic] = args.get("status", "mastered")
            if memory_store:
                state_path = os.path.join(memory_store.base, "learning-path.json")
                try:
                    with open(state_path, "w", encoding="utf-8") as f:
                        _json.dump({"nodes": statuses, "updated_at": _time.strftime("%Y-%m-%dT%H:%M:%S")}, f, ensure_ascii=False, indent=2)
                except OSError:
                    pass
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
        allow_skip: 是否允许跳过（默认 true）。
        """
        question = args.get("question", "")
        options = args.get("options", [])
        multi = bool(args.get("multi", False))
        allow_skip = bool(args.get("allow_skip", True))
        if not question:
            return "参数错误: question 不能为空"
        if not isinstance(options, list) or len(options) == 0:
            return "参数错误: options 不能为空且必须是数组"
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
            return "学生选择跳过。请尊重选择，给一个简短提示后继续下一个知识点。"
        answer = result.get("answer", "")
        return (
            f"[ask-result]\n"
            f"学生选择: {answer}\n"
            f"原题: {question}\n"
            f"正确选项: {json.dumps(options, ensure_ascii=False)}\n"
            "请判定对错、给出解析、推进教学。多选需逐个选项核查。"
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
            description="在项目内搜索正则表达式，返回 文件名:行号:内容。用于定位实现。",
            parameters={
                "pattern": {"type": "string", "description": "正则表达式"},
                "path": {"type": "string", "description": "搜索子目录（可选，默认整个项目）", "optional": True},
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
            "学生点击选项后结果回传给 agent，据此判定对错、给解析。",
            parameters={
                "question": {"type": "string", "description": "问题文本，如「Transformer 的 Q、K、V 代表什么？」"},
                "options": {
                    "type": "array",
                    "description": "选项列表，如 ['A. Query, Key, Value', 'B. Queue, Kernel, Vector']",
                    "items": {"type": "string"},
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
