"""编程教学 — 程序化执行判题与模板出题（Python）。

对齐既有模式：数学=程序化计算、语文/英语=程序化题库 → 编程=程序化执行。
代码行为的唯一可靠判定是「真的跑一遍」——严禁 LLM 读代码猜输出（历史上高频出错）。

安全边界（2026-08-15）：临时目录 cwd + 超时 + 输出截断；容器沙箱落地后升级隔离（§17.2）。
安全边界（2026-08-20 补）：执行前 ast 白名单校验（复用 render 校验模式）——封堵
文件/网络/子进程/dunder 逃逸链。威胁链：恶意学员 prompt 诱导 LLM 生成恶意代码 →
code_run 宿主解释器执行 → 读 api_key.json / 写宿主机（审核 P1）。
"""

import ast
import random
import re
import subprocess
import sys
import tempfile
import threading
from typing import Any

from luna_agent.engine.process_guard import apply_process_memory_limit

MAX_OUTPUT_CHARS = 4000
DEFAULT_TIMEOUT = 5
_CODE_FILENAME = "student_code.py"
_MAX_STUDENT_MEMORY = 1536 * 1024 * 1024  # 1.5GB：教学代码富余，拦截 OOM 攻击

# 允许导入的纯计算标准库（无一具备磁盘/网络/子进程能力）
_ALLOWED_IMPORTS = {
    "math", "random", "datetime", "time", "re", "string", "collections",
    "itertools", "functools", "statistics", "decimal", "fractions",
    "json", "copy", "textwrap", "bisect", "heapq", "operator",
}
# 危险内置/名字：文件、动态执行、逃逸辅助（input 放行——教学练习经 stdin 注入）
_BLOCKED_NAMES = {
    "open", "eval", "exec", "compile", "__import__", "breakpoint",
    "getattr", "setattr", "delattr", "globals", "locals", "vars",
    "type", "exit", "quit", "__builtins__", "__file__", "__loader__", "__spec__",
}


def _validate_code(code: str) -> str | None:
    """ast 白名单校验：仅允许教学 Python（纯计算标准库 + 无逃逸）。通过返回 None。"""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"代码语法错误: {e.msg} (line {e.lineno})"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in _ALLOWED_IMPORTS:
                    return f"禁止导入模块: {a.name}（仅允许纯计算标准库：math/random/collections 等）"
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                return "禁止相对导入"
            root = (node.module or "").split(".")[0]
            if root not in _ALLOWED_IMPORTS:
                return f"禁止导入模块: {node.module}（仅允许纯计算标准库）"
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _BLOCKED_NAMES:
                return f"禁止调用: {node.func.id}（代码执行仅用于教学练习，不允许文件/网络/系统操作）"
            if isinstance(node.func, ast.Attribute):
                # dunder 逃逸链：.__class__.__mro__[1].__subclasses__() 可拿任意类执行系统命令
                if node.func.attr.startswith("__") and node.func.attr.endswith("__"):
                    return f"禁止调用: .{node.func.attr}（教学代码禁止 dunder 访问）"
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                return f"禁止访问: .{node.attr}（教学代码禁止 dunder 访问）"
        elif isinstance(node, ast.Name) and node.id in _BLOCKED_NAMES:
            return f"禁止访问: {node.id}"
    return None


def _extract_traceback(err_text: str) -> str:
    """从 stderr/traceback 提取「错误类型 + 行号」摘要（教学定位用）。"""
    file_lines = re.findall(r'File "[^"]*", line (\d+)', err_text)
    err_types = re.findall(r"^(\w+(?:Error|Exception|Warning))\b", err_text, re.M)
    line = file_lines[-1] if file_lines else ""
    err_type = err_types[-1] if err_types else ""
    if err_type or line:
        return f"{err_type} at line {line}".strip()
    return err_text.strip().splitlines()[-1][:200] if err_text.strip() else "未知错误"


def run_python_code(code: str, input_text: str = "", timeout: int = DEFAULT_TIMEOUT) -> tuple[bool, str]:
    """执行学生 Python 代码（临时目录 + 超时 + 输出封顶）。返回 (ok, 输出或错误摘要)。

    用宿主解释器 sys.executable（与教学环境一致、无 PATH 依赖）；
    Popen + 双 reader 线程增量读 stdout/stderr——累计超 MAX_OUTPUT_CHARS 即 kill，
    死循环海量打印在超时前也封顶内存（subprocess.run 的 capture_output 无界缓冲）。
    """
    with tempfile.TemporaryDirectory(prefix="luna_code_") as tmp:
        with open(f"{tmp}/{_CODE_FILENAME}", "w", encoding="utf-8") as f:
            f.write(code)
        try:
            proc = subprocess.Popen(
                [sys.executable, _CODE_FILENAME],
                cwd=tmp,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            # 内存上限（审核 P2）：超时只防死循环，不防瞬时大分配 OOM 宿主
            apply_process_memory_limit(proc, _MAX_STUDENT_MEMORY)
        except FileNotFoundError:
            return False, "python 解释器不可用"

        out_buf: list[str] = []
        err_buf: list[str] = []
        overflow = threading.Event()

        def _drain(stream, buf: list[str]) -> None:
            try:
                for line in stream:
                    buf.append(line)
                    if sum(len(x) for x in buf) > MAX_OUTPUT_CHARS:
                        overflow.set()
                        proc.kill()
                        break
            except (ValueError, OSError):
                pass

        t_out = threading.Thread(target=_drain, args=(proc.stdout, out_buf), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, err_buf), daemon=True)
        t_out.start()
        t_err.start()
        try:
            if input_text:
                proc.stdin.write(input_text)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            return False, f"执行超时（>{timeout}s）"
        t_out.join(timeout=2)
        t_err.join(timeout=2)
        stdout = "".join(out_buf).strip()
        stderr = "".join(err_buf).strip()
        if overflow.is_set():
            # 输出超限被终止：视为教学提示而非失败（代码本身可能没"错"，只是打印失控）
            return True, stdout[:MAX_OUTPUT_CHARS] + f"\n…（输出超 {MAX_OUTPUT_CHARS} 字符，已终止）"
        if proc.returncode != 0:
            return False, _extract_traceback(stderr) or f"退出码 {proc.returncode}"
        output = stdout or "（无输出）"
        if len(output) > MAX_OUTPUT_CHARS:
            output = output[:MAX_OUTPUT_CHARS] + "\n…（输出截断）"
        if stderr:
            # 成功但 stderr 有内容（如 DeprecationWarning）：并入输出，防"无输出但成功"误导
            output += f"\n（stderr: {stderr[:500]}）"
        return True, output


def _normalize(text: str) -> str:
    return text.strip().replace("\r\n", "\n")


def code_run_handler(args: dict[str, Any]) -> str:
    """code_run 工具 handler：执行学生代码，可选对照 expected 程序化判定。"""
    code = str(args.get("code", "")).strip()
    if not code:
        return "参数错误: 缺少 code"
    if str(args.get("language", "python")).lower() != "python":
        return "参数错误: 仅支持 Python（language='python'）"
    err = _validate_code(code)
    if err:
        return (
            f"[code-run] 代码未通过安全校验: {err}\n"
            "[指令] 向学生解释原因：代码执行仅用于教学练习，文件读写/网络/系统调用不被允许，"
            "请引导学生改用纯计算写法。"
        )
    input_text = str(args.get("input", ""))
    try:
        timeout = int(args.get("timeout", DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    timeout = max(1, min(timeout, 15))
    ok, output = run_python_code(code, input_text, timeout)
    if not ok:
        return (
            f"[code-run] 执行失败: {output}\n"
            "[指令] 结合错误信息讲解原因，指出行号对应的问题，引导学生自己修复——"
            "严禁不运行就猜测代码行为。"
        )
    verdict = ""
    expected = args.get("expected")
    if expected is not None and str(expected).strip() != "":
        match = _normalize(output) == _normalize(str(expected))
        verdict = f"[判定] {'✅ 正确' if match else f'❌ 错误（期望: {expected}）'}\n"
    return f"[code-run] 输出:\n{output}\n{verdict}[指令] 基于真实运行结果讲解；错误时定位行号逐步分析。"


# ── 模板出题：每题程序化预生成答案（跑代码得真值，不靠 LLM 心算）──────────


def _execute_for_answer(code: str) -> str:
    ok, out = run_python_code(code)
    return out if ok else ""


def _gen_loop_sum():
    start = random.randint(0, 2)
    end = random.randint(start + 3, start + 6)
    code = f"total = 0\nfor i in range({start}, {end}):\n    total += i\nprint(total)"
    answer = str(sum(range(start, end)))
    distractors = {str(sum(range(start + 1, end))), str(sum(range(start, end - 1))), str(end - start)}
    return code, answer, sorted(distractors - {answer})


def _gen_loop_print():
    n = random.randint(2, 5)
    code = f"for i in range({n}):\n    print(i * 2)"
    answer = "\n".join(str(i * 2) for i in range(n))
    distractors = {"\n".join(str(i) for i in range(n)), "0\n2\n4\n6", "\n".join(str(i * 3) for i in range(n))}
    return code, answer, sorted(d for d in distractors - {answer} if d != answer)[:3]


def _gen_conditional():
    x = random.randint(0, 20)
    code = (
        f"x = {x}\n"
        "if x > 10:\n    print('big')\n"
        "elif x > 5:\n    print('medium')\n"
        "else:\n    print('small')"
    )
    answer = "big" if x > 10 else ("medium" if x > 5 else "small")
    others = [v for v in ("big", "medium", "small") if v != answer]
    return code, answer, others


def _gen_list_comp():
    n = random.randint(2, 6)
    nums = [random.randint(1, 9) for _ in range(n)]
    code = f"nums = {nums}\nprint([x * 2 for x in nums])"
    answer = str([x * 2 for x in nums])
    distractors = {str(nums), str([x + 2 for x in nums]), str(sorted(nums))}
    return code, answer, sorted(d for d in distractors - {answer} if d != answer)[:3]


def _gen_slice():
    s = random.choice(["hello", "python", "coding"])
    code = f"s = '{s}'\nprint(s[1:4])"
    answer = s[1:4]
    distractors = {s[0:3], s[1:5], s[2:4]}
    return code, answer, sorted(d for d in distractors - {answer} if d != answer)[:3]


_TEMPLATES = {
    "loop": (_gen_loop_sum, _gen_loop_print),
    "conditional": (_gen_conditional,),
    "list": (_gen_list_comp,),
    "slice": (_gen_slice,),
}


def code_quiz_handler(args: dict[str, Any]) -> str:
    """code_quiz 工具 handler：程序化模板出题（输出题），答案由真实执行生成。"""
    kind = str(args.get("kind", "all")).strip() or "all"
    if kind != "all" and kind not in _TEMPLATES:
        return f"参数错误: kind 仅支持 {' / '.join(sorted(_TEMPLATES))} / all"
    try:
        count = int(args.get("count", 1))
    except (TypeError, ValueError):
        count = 1
    count = max(1, min(count, 5))
    gens = [g for group in _TEMPLATES.values() for g in group] if kind == "all" else list(_TEMPLATES[kind])
    parts = []
    answers = []
    for i in range(count):
        gen = random.choice(gens)
        code, answer, distractors = gen()
        assert _execute_for_answer(code) == answer, f"模板答案与执行不一致: {code}"  # 程序化自校验
        options = [answer] + distractors[:3]
        random.shuffle(options)
        letters = "ABCD"
        options_text = " / ".join(f"{letters[j]}. {options[j]}" for j in range(len(options)))
        correct = letters[options.index(answer)]
        answers.append(correct)
        parts.append(
            f"[题目 {i + 1} | {kind}]\n```python\n{code}\n```\n[问题] 这段代码的输出是什么？\n[选项] {options_text}"
        )
    parts.append(
        "[标准答案] " + "、".join(f"第{j + 1}题 {c}" for j, c in enumerate(answers))
        + "\n[指令] 一次只出上面一道题。用 ask_user 工具呈现（题干=代码+「输出是什么？」，选项照抄）。"
        "学生作答后对照[标准答案]判定，严禁自行判定或凭记忆改答案——答案由程序化执行生成。"
        "答错：讲解析（指出代码执行过程）+ memory_save 沉淀到 quiz-wrong-编程-<知识点>。"
    )
    return "\n\n".join(parts)
