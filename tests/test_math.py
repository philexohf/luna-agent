"""数学工具测试 — sympy 精确计算 / 判题回代 / 模板出题 / 工具注册。

数学是防 LLM 心算事故的核心机制（2026-08-14 事故域）：出题不靠模型、判题不靠模型，
本测试锁定教学/ 包剥离后的确定性行为。
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.math import math_calc, math_problem, math_verify  # noqa: E402


def _sympy_available() -> bool:
    try:
        import sympy  # noqa: F401
        return True
    except ImportError:
        return False


_SKIP_NO_SYMPY = pytest.mark.skipif(not _sympy_available(), reason="需要 sympy")


@_SKIP_NO_SYMPY
class TestMathCalc:
    def test_simplify_basic(self):
        out = math_calc({"expression": "2*x + 3*x"})
        assert "[math]" in out and "5*x" in out

    def test_solve_linear(self):
        out = math_calc({"expression": "2*x + 3 = 11", "operation": "solve"})
        assert "[math]" in out and "4" in out

    def test_evalf(self):
        out = math_calc({"expression": "sqrt(8)", "operation": "evalf"})
        assert "[math]" in out and "2.828" in out

    def test_missing_expression(self):
        assert "缺少 expression" in math_calc({})

    def test_invalid_expression(self):
        out = math_calc({"expression": "x +"})
        assert "[math-error]" in out

    def test_missing_sympy_friendly_error(self, monkeypatch):
        """sympy 未安装时返回友好提示，不抛异常。"""

        def _raise(_=None):
            raise RuntimeError("缺少 sympy")

        monkeypatch.setattr("luna_agent.teaching.math._sympy", _raise)
        out = math_calc({"expression": "1+1"})
        assert "[math-error]" in out and "sympy" in out


@_SKIP_NO_SYMPY
class TestMathVerify:
    def test_expected_match(self):
        out = math_verify({"expected": "2*x", "answer": "x + x"})
        assert "正确" in out

    def test_expected_mismatch(self):
        out = math_verify({"expected": "2*x", "answer": "x + 1"})
        assert "不正确" in out

    def test_backsubstitution_correct(self):
        out = math_verify({"problem": "x**2 = 4", "answer": "2"})
        assert "正确" in out

    def test_backsubstitution_wrong(self):
        out = math_verify({"problem": "x**2 = 4", "answer": "3"})
        assert "不成立" in out

    def test_answer_only_numeric(self):
        out = math_verify({"answer": "1/4"})
        assert "[verify]" in out and "0.25" in out

    def test_missing_answer(self):
        assert "缺少 answer" in math_verify({"expected": "1"})


@_SKIP_NO_SYMPY
class TestMathProblem:
    def test_linear(self):
        out = math_problem({"kind": "linear"})
        assert "【题目】解方程" in out and "x =" in out

    def test_quadratic(self):
        out = math_problem({"kind": "quadratic"})
        assert "【题目】" in out and "【标准答案】" in out

    def test_fraction(self):
        out = math_problem({"kind": "fraction"})
        assert "化简分数" in out

    def test_percent(self):
        out = math_problem({"kind": "percent"})
        assert "求" in out and "【标准答案】" in out

    def test_arithmetic(self):
        out = math_problem({"kind": "arithmetic"})
        assert "计算" in out

    def test_unknown_kind(self):
        out = math_problem({"kind": "trig"})
        assert "未知题型" in out


class TestToolsRegistration:
    def test_math_tools_registered_and_readonly(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        tools = {t.name: t for t in make_tools(str(tmp_path))}
        for name in ("math_calc", "math_verify", "math_problem"):
            assert name in tools, name
            assert tools[name].readonly is True
