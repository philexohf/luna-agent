"""六年级数学题型测试 —— 从题面独立重算真值，锁死两种口径。

1. **π 取 3.14**（不用 sympy 的 `pi`）：圆类题的答案必须是 3.14 口径的有限小数，
   不得出现 `3.14159…`。这是小学与中学的分界线，错了家长一眼看出来 ——
   而且比 LLM 幻觉更隐蔽，因为它看起来"很精确"。
2. **答案形态跟随教材**：分数保留分数形式（不转小数）、比写成 `a:b`、单位按进率
   （面积 100 / 体积 1000 是六年级最易错处）。

验证方式是「从生成的题面文本独立重算」而不是「比对生成器内部变量」——
后者只验证代码自洽，前者才能发现题面与答案不一致。
"""

import random
import re
import sys
from fractions import Fraction
from math import gcd
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.math import PROBLEM_KINDS, math_problem  # noqa: E402

SAMPLES = 40


def _sympy_available() -> bool:
    try:
        import sympy  # noqa: F401
        return True
    except ImportError:
        return False


pytestmark = pytest.mark.skipif(not _sympy_available(), reason="需要 sympy")


# ═══════════════════════════════════════════════════════════════════════
# 独立实现的两个小工具（刻意不复用被测模块的函数：复用会让断言失去意义）
# ═══════════════════════════════════════════════════════════════════════


def _dec(fr: Fraction) -> str:
    """精确分数 → 十进制字符串（整除写整数，否则去尾零）。除不尽即断言失败。"""
    n, d = fr.numerator, fr.denominator
    assert d > 0
    whole, rem = divmod(abs(n), d)
    if rem == 0:
        return f"-{whole}" if n < 0 else str(whole)
    digits = ""
    while rem:
        assert len(digits) < 20, f"{fr} 除不尽（不应出现在小学题中）"
        rem *= 10
        digits += str(rem // d)
        rem %= d
    s = f"{whole}.{digits}"
    return f"-{s}" if n < 0 else s


def _question(out: str) -> str:
    m = re.search(r"【题目】(.+)", out)
    assert m, f"缺【题目】: {out}"
    return m.group(1).strip()


def _answer(out: str) -> str:
    m = re.search(r"【标准答案】(.+)", out)
    assert m, f"缺【标准答案】: {out}"
    return m.group(1).strip()


# 独立声明的单位进率表（与 teaching/math.py 的表互为交叉校验：
# 任一侧写错，本测试即失败——这正是它存在的意义）
_EXPECTED_RATES = {
    ("千米", "米"): 1000,
    ("米", "分米"): 10,
    ("米", "厘米"): 100,
    ("厘米", "毫米"): 10,
    ("平方米", "平方分米"): 100,
    ("平方分米", "平方厘米"): 100,
    ("平方米", "平方厘米"): 10000,
    ("公顷", "平方米"): 10000,
    ("立方米", "立方分米"): 1000,
    ("立方分米", "立方厘米"): 1000,
    ("升", "毫升"): 1000,
    ("立方分米", "毫升"): 1000,
    ("吨", "千克"): 1000,
    ("千克", "克"): 1000,
    ("时", "分"): 60,
    ("分", "秒"): 60,
}


class TestPiIsThreePointFourteen:
    def test_circumference_from_radius(self):
        seen_radius = False
        for _ in range(SAMPLES):
            out = math_problem({"kind": "circle_circumference"})
            q, a = _question(out), _answer(out)
            assert "3.14159" not in out and "3.1416" not in out
            assert "π 取 3.14" in out
            r = re.search(r"半径是 (\d+) 厘米，求它的周长", q)
            if not r:
                continue
            seen_radius = True
            expect = Fraction(314, 100) * 2 * int(r.group(1))
            assert a == f"{_dec(expect)} 厘米", out
        assert seen_radius, "40 次抽样未覆盖「给半径求周长」分支"

    def test_circumference_from_diameter(self):
        seen_diameter = False
        for _ in range(SAMPLES):
            out = math_problem({"kind": "circle_circumference"})
            d = re.search(r"直径是 (\d+) 厘米", _question(out))
            if not d:
                continue
            seen_diameter = True
            expect = Fraction(314, 100) * int(d.group(1))
            assert _answer(out) == f"{_dec(expect)} 厘米", out
        assert seen_diameter, "40 次抽样未覆盖「给直径求周长」分支"

    def test_circle_area(self):
        for _ in range(SAMPLES):
            out = math_problem({"kind": "circle_area"})
            r = re.search(r"半径是 (\d+) 厘米，求它的面积", _question(out))
            assert r, out
            expect = Fraction(314, 100) * int(r.group(1)) ** 2
            assert _answer(out) == f"{_dec(expect)} 平方厘米", out
            assert "π 取 3.14" in out


class TestAnswerForm:
    def test_fraction_operands_are_reduced(self):
        """题面分数必须既约：`1/2 × 2/4` 这种写法教材里不出现，会让人以为题出错了。"""
        for kind in ("frac_mul", "frac_div"):
            for _ in range(SAMPLES):
                q = _question(math_problem({"kind": kind}))
                parts = re.findall(r"(\d+)/(\d+)", q)
                assert len(parts) == 2, q
                for n, d in parts:
                    assert Fraction(int(n), int(d)).denominator == int(d), q

    def test_fraction_answers_stay_fractions(self):
        """分数答案不转小数（math_calc 保留精确形式的方向与教材一致）。"""
        for kind in ("frac_mul", "frac_div"):
            for _ in range(SAMPLES):
                out = math_problem({"kind": kind})
                op = "×" if kind == "frac_mul" else "÷"
                a, b = (int(x) for x in re.search(r"(\d+)/(\d+) " + op, _question(out)).groups())
                c, d = (int(x) for x in re.findall(r"(\d+)/(\d+)", _question(out))[1])
                expect = Fraction(a, b) * Fraction(c, d) if kind == "frac_mul" else Fraction(a, b) / Fraction(c, d)
                assert Fraction(_answer(out)) == expect, out
                assert "." not in _answer(out), f"分数答案被写成小数: {out}"

    def test_fraction_simplify_question_is_reducible(self):
        """「化简分数」的题面必须本身可约，否则是道空题。"""
        for _ in range(SAMPLES):
            out = math_problem({"kind": "fraction"})
            n, d = (int(x) for x in re.search(r"化简分数 (\d+)/(\d+)", _question(out)).groups())
            assert gcd(n, d) > 1, f"题面不可约，化简题无意义: {out}"
            assert _answer(out) == str(Fraction(n, d)), out

    def test_ratio_answer_is_a_colon_b(self):
        for _ in range(SAMPLES):
            out = math_problem({"kind": "ratio_simplify"})
            a, b = (int(x) for x in re.search(r"化简比 (\d+):(\d+)", _question(out)).groups())
            ans = _answer(out)
            assert re.fullmatch(r"\d+:\d+", ans), f"比必须写成 a:b: {out}"
            ra, rb = (int(x) for x in ans.split(":"))
            assert Fraction(a, b) == Fraction(ra, rb), out
            assert (ra, rb) == (1, 1) or Fraction(ra, rb).denominator == rb  # 已最简

    def test_percent_answer_is_decimal_not_fraction(self):
        """百分数按教材习惯写十进制（38.16），不写 954/25。"""
        for _ in range(SAMPLES):
            out = math_problem({"kind": "percent"})
            base, pct = (int(x) for x in re.search(r"求 (\d+) 的 (\d+)%", _question(out)).groups())
            ans = _answer(out)
            assert "/" not in ans, f"百分数答案不该是分数: {out}"
            assert ans == _dec(Fraction(base * pct, 100)), out


class TestUnitConversion:
    def test_rate_table_matches_independent_table(self):
        """面积 100 / 体积 1000 是六年级最易错处，用独立表交叉校验。"""
        seen_volume = False
        seen_area = False
        for _ in range(SAMPLES * 3):
            out = math_problem({"kind": "unit_convert"})
            m = re.search(r"([\d.]+) (\S+) = \( \) (\S+)", _question(out))
            assert m, out
            value_s, big, small = m.group(1), m.group(2), m.group(3)
            rate = _EXPECTED_RATES.get((big, small))
            assert rate is not None, f"进率表缺 {big}→{small}"
            seen_area = seen_area or rate == 100
            seen_volume = seen_volume or (rate == 1000 and big == "立方米")
            expect = Fraction(value_s) * rate
            assert _answer(out) == _dec(expect), out
            assert f"1 {big} = {rate} {small}" in out, out
        assert seen_area, "未覆盖面积进率 100"
        assert seen_volume, "未覆盖体积进率 1000"


class TestCountParameter:
    def test_count_emits_multiple_numbered_blocks(self):
        out = math_problem({"kind": "frac_mul", "count": 3})
        assert out.count("【题目】") == 3
        for i in (1, 2, 3):
            assert f"[第 {i} 题]" in out

    def test_single_count_has_no_numbering(self):
        out = math_problem({"kind": "frac_mul"})
        assert out.count("【题目】") == 1
        assert "[第" not in out

    @pytest.mark.parametrize(("raw", "expect_blocks"), [(0, 1), (-5, 1), (99, 10), ("abc", 1), (None, 1)])
    def test_count_is_clamped(self, raw, expect_blocks):
        args = {"kind": "arithmetic", "count": raw} if raw is not None else {"kind": "arithmetic"}
        assert math_problem(args).count("【题目】") == expect_blocks


class TestGeneratorInvariants:
    def test_every_kind_produces_answer_and_solution(self):
        for kind in PROBLEM_KINDS:
            for _ in range(10):
                out = math_problem({"kind": kind})
                assert "【题目】" in out and "【标准答案】" in out and "【解析】" in out, (kind, out)
                assert "未知题型" not in out, (kind, out)
                assert "[math-error]" not in out, (kind, out)

    def test_no_unresolved_decimal_sentinel(self):
        """`…` 是「除不尽」的哨兵：全部题型都不该出现（出现即答案不精确）。"""
        for kind in PROBLEM_KINDS:
            for _ in range(20):
                out = math_problem({"kind": kind})
                assert "…" not in _answer(out), (kind, out)

    def test_linear_solution_is_not_garbled(self):
        """解析曾把 `3x = 17 - 5` 印成 `x = 3x = 17 - 5`（2026-09-14 修）。"""
        for _ in range(SAMPLES):
            out = math_problem({"kind": "linear"})
            assert not re.search(r"x = \d+x", out), out
            m = re.search(r"解方程 (\d+)x \+ (\d+) = (\d+)", _question(out))
            a, b, c = (int(x) for x in m.groups())
            assert _answer(out) == f"x = {Fraction(c - b, a)}", out

    def test_seeded_reproducibility(self):
        """同种子同结果（失败可复现，不是"偶发"）。"""
        random.seed(20260914)
        first = [math_problem({"kind": k}) for k in PROBLEM_KINDS]
        random.seed(20260914)
        second = [math_problem({"kind": k}) for k in PROBLEM_KINDS]
        assert first == second


class TestToolSchema:
    def test_tool_description_lists_every_kind(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        tool = {t.name: t for t in make_tools(str(tmp_path))}["math_problem"]
        for kind in PROBLEM_KINDS:
            assert kind in tool.description, kind
        assert "count" in tool.parameters
