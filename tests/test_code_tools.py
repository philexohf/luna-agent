"""编程教学工具测试 — code_run 程序化执行 / code_quiz 模板出题（答案由执行生成）。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.code import (  # noqa: E402
    _validate_code,
    code_quiz_handler,
    code_run_handler,
    run_python_code,
)


class TestRunPythonCode:
    def test_correct_output(self):
        ok, out = run_python_code("print(1 + 2)")
        assert ok and out == "3"

    def test_exception_line_number(self):
        ok, out = run_python_code("x = 1\nprint(y)")
        assert not ok
        assert "NameError" in out
        assert "line 2" in out

    def test_timeout(self):
        ok, out = run_python_code("while True:\n    pass", timeout=1)
        assert not ok and "超时" in out

    def test_output_truncated(self):
        ok, out = run_python_code("print('x' * 10000)")
        assert ok
        assert "已终止" in out  # 输出超限被终止（新版语义：超 MAX_OUTPUT_CHARS 即 kill）

    def test_stdin(self):
        ok, out = run_python_code("print(input().upper())", input_text="hi")
        assert ok and out == "HI"

    def test_flood_print_capped_before_timeout(self):
        """评审 P2-2：海量打印死循环——输出超限即终止（测试本身不 OOM）。"""
        ok, out = run_python_code('while True:\n    print("x" * 1000)', timeout=10)
        assert "已终止" in out  # 超限 kill，而非等超时
        assert len(out) < 20000  # 输出封顶，未无限缓冲

    def test_stderr_warning_merged_on_success(self):
        """评审 P3-2：成功但 stderr 有警告 → 并入输出，防"无输出但成功"误导。"""
        import warnings
        ok, out = run_python_code("import warnings\nwarnings.warn('deprecated')\nprint('done')")
        assert ok and "done" in out
        assert "stderr" in out and "deprecated" in out

    def test_interpreter_unavailable(self, monkeypatch):
        """评审 P2-1：使用 sys.executable——宿主解释器失效时明确报错。"""
        monkeypatch.setattr("luna_agent.teaching.code.sys.executable", "不存在的解释器.exe")
        ok, out = run_python_code("print(1)")
        assert not ok and "解释器不可用" in out


class TestCodeRunHandler:
    def test_missing_code(self):
        assert "缺少 code" in code_run_handler({})

    def test_language_restriction(self):
        assert "仅支持 Python" in code_run_handler({"code": "x", "language": "js"})

    def test_expected_match(self):
        out = code_run_handler({"code": "print(2 + 3)", "expected": "5"})
        assert "✅ 正确" in out

    def test_expected_mismatch(self):
        out = code_run_handler({"code": "print(2 + 3)", "expected": "6"})
        assert "❌ 错误" in out

    def test_error_with_guidance(self):
        out = code_run_handler({"code": "print(undefined_var)"})
        assert "执行失败" in out
        assert "NameError" in out


class TestCodeSafetyAllowlist:
    """审核 P1：ast 白名单封堵文件/网络/子进程/dunder 逃逸链（教学练习仍全量可用）。"""

    def test_normal_teaching_code_passes(self):
        cases = [
            "total = 0\nfor i in range(5):\n    total += i\nprint(total)",
            "print(input().upper())",  # input 教学合法（stdin 注入）
            "nums = [x * 2 for x in range(3)]\nprint(nums)",
            "import math\nprint(math.sqrt(16))",
            "from random import randint\nprint(randint(1, 6))",
            "import re\nprint(re.sub(r'\\d', '#', 'a1b2'))",
            "print(''.join(str(i) for i in range(3)))",
        ]
        for code in cases:
            assert _validate_code(code) is None, code

    def test_file_access_blocked(self):
        out = code_run_handler({"code": "print(open('api_key.json').read())"})
        assert "未通过安全校验" in out
        assert "open" in out

    def test_import_blocked(self):
        for code in ("import os\nprint(os.getcwd())", "import subprocess", "import socket"):
            assert _validate_code(code) is not None, code

    def test_dynamic_exec_blocked(self):
        for code in ("eval('1+1')", "exec('x=1')", "compile('1', '<s>', 'eval')", "__import__('os')"):
            assert _validate_code(code) is not None, code

    def test_dunder_escape_blocked(self):
        for code in ("print(''.__class__)", "print(().__class__.__mro__)", "print(vars())", "print(type('x', (), {}))"):
            assert _validate_code(code) is not None, code

    def test_getattr_escape_blocked(self):
        assert _validate_code("print(getattr('', '__class__'))") is not None

    def test_syntax_error_reported(self):
        assert "语法错误" in (_validate_code("def f(:\n") or "")


class TestCodeQuizHandler:
    def test_questions_have_options_and_answer(self):
        out = code_quiz_handler({"kind": "loop", "count": 2})
        assert "[题目 1" in out and "[题目 2" in out
        assert "[选项] A." in out
        assert "[标准答案]" in out
        assert "ask_user" in out

    def test_invalid_kind(self):
        assert "参数错误" in code_quiz_handler({"kind": "nope"})

    def test_generated_answer_matches_execution(self):
        """程序化自校验：code_quiz_handler 内部 assert 每次生成都验证「答案 == 真实执行」。

        本测试遍历全部题型多抽几组——handler 内的 assert 失败会直接抛异常，
        等价于验证「题目可执行且 [标准答案] 与执行一致」。
        """
        import re

        for kind in ("loop", "conditional", "list", "slice", "all"):
            out = code_quiz_handler({"kind": kind, "count": 3})
            codes = re.findall(r"```python\n(.*?)\n```", out, re.S)
            answers_line = [l for l in out.splitlines() if l.startswith("[标准答案]")][0]
            answers = re.findall(r"第\d+题 ([A-D])", answers_line)
            assert len(codes) == len(answers) == 3, kind
