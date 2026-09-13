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


# ═══════════════════════════════════════════════════════════════════════
# 2026-09-14 增补：六年级全册其余 14 个题型
# ═══════════════════════════════════════════════════════════════════════
# 每个类都从**题面文本**反解参数再独立重算，不复用生成器内部变量：
# 复用只能证明代码自洽，反解才能抓住「题面与答案不一致」——
# 本次就靠这个手法抓到了 solve_proportion 第二形式答案真错、以及
# percent_change 解析与答案不同号两处缺陷。


class TestKindRegistry:
    """kind 全集、注册表、分组三者必须一致 —— 少登记一处就是「加了 kind 却调不到」。"""

    def test_registry_and_catalog_are_bijective(self):
        from luna_agent.teaching.math import _PROBLEM_GENERATORS

        assert set(_PROBLEM_GENERATORS) == set(PROBLEM_KINDS), set(_PROBLEM_GENERATORS) ^ set(PROBLEM_KINDS)
        assert len(PROBLEM_KINDS) == len(set(PROBLEM_KINDS)), "kind 全集里有重复"

    def test_problem_kinds_derived_from_groups(self):
        from luna_agent.teaching.math import KIND_GROUPS, kinds_catalog

        flat = [k for _g, ks in KIND_GROUPS for k in ks]
        assert flat == list(PROBLEM_KINDS), "PROBLEM_KINDS 必须由 KIND_GROUPS 派生且同序"
        catalog = kinds_catalog()
        for kind in PROBLEM_KINDS:
            assert kind in catalog, kind

    def test_fourteen_sixth_grade_kinds_registered(self):
        expected = {
            "frac_mixed", "word_fraction", "ratio_share", "ring_area", "percent_change",
            "negative_number", "discount", "interest", "tax",
            "cylinder_surface", "cylinder_volume", "cone_volume",
            "scale", "solve_proportion",
        }
        assert expected <= set(PROBLEM_KINDS), expected - set(PROBLEM_KINDS)


class TestFractionMixed:
    """分数四则混合：考的是运算顺序，不是分数运算本身。"""

    _BRACKETED = re.compile(r"^\((\d+)/(\d+) \+ (\d+)/(\d+)\) × (\d+)/(\d+)$")
    _PLAIN = re.compile(r"^(\d+)/(\d+) \+ (\d+)/(\d+) × (\d+)/(\d+)$")

    def test_both_forms_match_independent_recomputation(self):
        seen = set()
        for _ in range(SAMPLES * 3):
            out = math_problem({"kind": "frac_mixed"})
            q, ans = _question(out), _answer(out)
            assert q.startswith("计算 "), q
            q = q.removeprefix("计算 ")
            m = self._BRACKETED.match(q)
            if m:
                seen.add("bracketed")
                a, b, c, d, e, f = (int(x) for x in m.groups())
                expect = (Fraction(a, b) + Fraction(c, d)) * Fraction(e, f)
                assert "先算括号" in out, out
            else:
                m = self._PLAIN.match(q)
                assert m, f"题面不匹配任何已知形式: {q}"
                seen.add("plain")
                a, b, c, d, e, f = (int(x) for x in m.groups())
                expect = Fraction(a, b) + Fraction(c, d) * Fraction(e, f)
                assert "先乘除后加减" in out, out
            assert Fraction(ans) == expect, out
        assert seen == {"bracketed", "plain"}, f"未覆盖两种形式: {seen}"

    def test_operands_reduced_and_answer_stays_fraction(self):
        for _ in range(SAMPLES):
            out = math_problem({"kind": "frac_mixed"})
            for n, d in re.findall(r"(\d+)/(\d+)", _question(out)):
                assert gcd(int(n), int(d)) == 1, out
            assert "." not in _answer(out), f"分数答案不该写成小数: {out}"


class TestRatioShare:
    """按比分配：总量守恒 + 比既约 + 每份整数。"""

    def test_total_conserved_and_ratio_preserved(self):
        seen_parts = set()
        for _ in range(SAMPLES * 2):
            out = math_problem({"kind": "ratio_share"})
            q, ans = _question(out), _answer(out)
            m = re.search(r"有 (\d+) ([^，]+)，按 ([\d:]+) 分给", q)
            assert m, q
            total, obj, ratio_text = int(m.group(1)), m.group(2), m.group(3)
            ratio = [int(x) for x in ratio_text.split(":")]
            seen_parts.add(len(ratio))
            g = ratio[0]
            for r in ratio[1:]:
                g = gcd(g, r)
            assert g == 1, f"题面的比未化简: {q}"
            got = re.findall(r"([甲乙丙]) (\d+) ([^，]+)", ans)
            assert len(got) == len(ratio), f"分配份数与比不符: {out}"
            nums = [int(n) for _name, n, _u in got]
            unit = got[0][2]
            assert all(u == unit for _n, _v, u in got), out
            assert obj.startswith(unit), f"题面量词与答案量词不一致: {out}"
            assert sum(nums) == total, f"分配后总量不守恒: {out}"
            per = Fraction(nums[0], ratio[0])
            assert all(Fraction(n, r) == per for n, r in zip(nums, ratio)), out
            assert per.denominator == 1, f"每份必须是整数: {out}"
        assert seen_parts == {2, 3}, f"未覆盖两份/三份: {seen_parts}"


class TestRingArea:
    def test_matches_independent_computation(self):
        for _ in range(SAMPLES):
            out = math_problem({"kind": "ring_area"})
            m = re.search(r"外圆半径是 (\d+) 厘米，内圆半径是 (\d+) 厘米", _question(out))
            assert m, _question(out)
            big_r, small_r = int(m.group(1)), int(m.group(2))
            assert big_r > small_r, out
            expect = Fraction(314, 100) * (big_r * big_r - small_r * small_r)
            assert _answer(out) == f"{_dec(expect)} 平方厘米", out
            assert "π 取 3.14" in out and "3.14159" not in out, out


class TestPercentChange:
    def test_matches_independent_computation(self):
        seen = set()
        for _ in range(SAMPLES):
            out = math_problem({"kind": "percent_change"})
            m = re.search(r"甲数是 (\d+)，乙数是 (\d+)，甲数比乙数(多|少)百分之几？", _question(out))
            assert m, _question(out)
            a, b, word = int(m.group(1)), int(m.group(2)), m.group(3)
            seen.add(word)
            # 「多」取（甲-乙），「少」取（乙-甲）——教材口径下这个差恒为正
            delta = a - b if word == "多" else b - a
            assert delta > 0, out
            expect = Fraction(delta, b) * 100
            assert expect.denominator == 1, f"百分数不是整数（超纲）: {out}"
            assert _answer(out) == f"{expect.numerator}%", out
            # 解析里的算式必须与结果同号：曾出现「-6 ÷ 40 × 100% = 15%」
            assert f"{delta} ÷ {b} × 100% = {expect.numerator}%" in out, out
            assert f"-{delta} ÷" not in out, out
        assert seen == {"多", "少"}, f"未覆盖多/少两种问法: {seen}"


# 独立声明的折扣表（与 teaching/math.py 的 _DISCOUNTS 互为交叉校验）
_DISCOUNT_MULT = {
    "五折": 50, "六折": 60, "七折": 70, "七五折": 75,
    "八折": 80, "八五折": 85, "九折": 90, "九五折": 95,
}


class TestDiscount:
    """折扣：正求现价与反求原价必须互为逆运算。"""

    def test_forward_and_reverse(self):
        seen = set()
        for _ in range(SAMPLES * 2):
            out = math_problem({"kind": "discount"})
            q, ans = _question(out), _answer(out)
            fwd = re.search(r"原价 (\d+) 元，现在打(\S+?)出售", q)
            if fwd:
                seen.add("forward")
                price, name = int(fwd.group(1)), fwd.group(2)
                assert name in _DISCOUNT_MULT, f"未知折数写法: {name}"
                expect = Fraction(price * _DISCOUNT_MULT[name], 100)
                assert expect.denominator == 1, f"现价必须是整数: {out}"
                assert ans == f"{_dec(expect)} 元", out
                continue
            rev = re.search(r"打(\S+?)出售，售价是 ([\d.]+) 元", q)
            assert rev, q
            seen.add("reverse")
            name, pay = rev.group(1), Fraction(rev.group(2))
            expect = pay * 100 / _DISCOUNT_MULT[name]
            assert expect.denominator == 1, out
            assert ans == f"{_dec(expect)} 元", out
        assert seen == {"forward", "reverse"}, seen


class TestInterest:
    def test_matches_independent_computation(self):
        seen = set()
        for _ in range(SAMPLES):
            out = math_problem({"kind": "interest"})
            m = re.search(r"把 (\d+) 元存入银行，存期 (\d+) 年，年利率是 ([\d.]+)%。", _question(out))
            assert m, _question(out)
            principal, years, rate = int(m.group(1)), int(m.group(2)), Fraction(m.group(3))
            interest = Fraction(principal) * rate / 100 * years
            assert interest.denominator == 1, f"利息不是整数（超出口算范围）: {out}"
            if "一共可以取回" in _question(out):
                seen.add("total")
                expect = principal + interest
                assert "本金 + 利息" in out, out
            else:
                seen.add("interest")
                expect = interest
            assert _answer(out) == f"{_dec(expect)} 元", out
        assert seen == {"total", "interest"}, seen


class TestTax:
    def test_tax_forward_and_reverse(self):
        seen = set()
        for _ in range(SAMPLES * 2):
            out = math_problem({"kind": "tax"})
            q, ans = _question(out), _answer(out)
            fwd = re.search(r"营业额是 (\d+) 元。如果按营业额的 (\d+)%", q)
            if fwd:
                seen.add("forward")
                expect = Fraction(int(fwd.group(1)) * int(fwd.group(2)), 100)
                assert expect.denominator == 1, f"税额必须是整数: {out}"
                assert ans == f"{_dec(expect)} 元", out
                continue
            rev = re.search(r"缴纳营业税 (\d+) 元。如果按营业额的 (\d+)%", q)
            if rev:
                seen.add("reverse")
                expect = Fraction(int(rev.group(1)) * 100, int(rev.group(2)))
                assert expect.denominator == 1, out
                assert ans == f"{_dec(expect)} 元", out
        assert seen == {"forward", "reverse"}, f"未覆盖正求/反求: {seen}"

    def test_cheng_forward_and_reverse(self):
        """成数：「增产三成」= 乘 1.3，且解析必须显式换算成百分数。"""
        seen = set()
        for _ in range(SAMPLES * 2):
            out = math_problem({"kind": "tax"})
            q, ans = _question(out), _answer(out)
            if "收稻谷" not in q:
                continue  # tax 的另一半是税率题，由 test_tax_forward_and_reverse 负责
            m = re.search(r"去年收稻谷 (\d+) 吨，今年比去年(增产|减产) (\d+) 成", q)
            if m:
                seen.add("forward")
                last, word, cheng = int(m.group(1)), m.group(2), int(m.group(3))
                factor = Fraction(10 + cheng, 10) if word == "增产" else Fraction(10 - cheng, 10)
                expect = Fraction(last) * factor
                assert expect.denominator == 1, out
                assert ans == f"{_dec(expect)} 吨", out
                assert f"{cheng * 10}%" in out, f"「几成」必须换算成百分数: {out}"
                continue
            m = re.search(r"今年收稻谷 (\d+) 吨，比去年(增产|减产) (\d+) 成", q)
            assert m, q
            seen.add("reverse")
            this, word, cheng = int(m.group(1)), m.group(2), int(m.group(3))
            factor = Fraction(10 + cheng, 10) if word == "增产" else Fraction(10 - cheng, 10)
            expect = Fraction(this) / factor
            assert expect.denominator == 1, out
            assert ans == f"{_dec(expect)} 吨", out
        assert seen == {"forward", "reverse"}, f"未覆盖正求/反求: {seen}"


class TestScale:
    """比例尺：三种问法都要能反算回同一个比例尺。"""

    def test_three_variants(self):
        seen = set()
        for _ in range(SAMPLES * 2):
            out = math_problem({"kind": "scale"})
            q, ans = _question(out), _answer(out)
            m = re.search(r"比例尺是 1:(\d+) 的地图上，量得甲、乙两地的距离是 (\d+) 厘米", q)
            if m:
                seen.add("to_real")
                den, cm = int(m.group(1)), int(m.group(2))
                expect = Fraction(cm * den, 100000)  # 1 千米 = 100000 厘米
                assert expect.denominator == 1, f"实际距离必须是整数千米: {out}"
                assert ans == f"{_dec(expect)} 千米", out
                continue
            m = re.search(r"实际距离是 ([\d.]+) 千米。在一幅比例尺是 1:(\d+) 的地图上", q)
            if m:
                seen.add("to_map")
                expect = Fraction(m.group(1)) * 100000 / int(m.group(2))
                assert expect.denominator == 1, out
                assert ans == f"{_dec(expect)} 厘米", out
                continue
            m = re.search(r"图上距离是 (\d+) 厘米，实际距离是 ([\d.]+) 千米", q)
            assert m, q
            seen.add("find_scale")
            expect = Fraction(m.group(2)) * 100000 / int(m.group(1))
            assert expect.denominator == 1, out
            assert ans == f"1:{expect.numerator}", out
        assert seen == {"to_real", "to_map", "find_scale"}, f"未覆盖三种问法: {seen}"


class TestSolveProportion:
    def test_cross_product_holds(self):
        """内项积 = 外项积。x 在外项位与在内项位都要验。"""
        seen = set()
        for _ in range(SAMPLES):
            out = math_problem({"kind": "solve_proportion"})
            q, ans = _question(out), _answer(out)
            assert q.startswith("解比例 "), q
            q = q.removeprefix("解比例 ")
            x0 = int(ans.split("=", 1)[1].strip())
            if q.startswith("x : "):
                seen.add("x_outer")
                a, b, c = (int(v) for v in re.search(r"x : (\d+) = (\d+) : (\d+)", q).groups())
                assert Fraction(x0) == Fraction(a * b, c), out
            else:
                seen.add("x_inner")
                a, b, c = (int(v) for v in re.search(r"(\d+) : (\d+) = x : (\d+)", q).groups())
                assert Fraction(x0) == Fraction(a * c, b), out
            # 解析里的最后一步除法结果必须与答案一致
            assert f"= {x0}" in out, out
        assert seen == {"x_outer", "x_inner"}, f"未覆盖 x 的两种位置: {seen}"


class TestCylinderAndCone:
    _PI = Fraction(314, 100)

    def test_cylinder_surface_full_and_lateral(self):
        seen = set()
        for _ in range(SAMPLES * 2):
            out = math_problem({"kind": "cylinder_surface"})
            q, ans = _question(out), _answer(out)
            m = re.search(r"底面半径是 (\d+) 厘米，高是 (\d+) 厘米，求它的表面积", q)
            if m:
                seen.add("full")
                r, h = int(m.group(1)), int(m.group(2))
                expect = 2 * self._PI * r * h + 2 * (self._PI * r * r)
                assert ans == f"{_dec(expect)} 平方厘米", out
                assert "侧面积" in out and "底面积" in out, out
                continue
            m = re.search(r"底面半径是 (\d+) 厘米，长 (\d+) 厘米", q)
            assert m, q
            seen.add("lateral")
            r, h = int(m.group(1)), int(m.group(2))
            assert ans == f"{_dec(2 * self._PI * r * h)} 平方厘米", out
            assert "没有底面" in out, f"通风管必须点明无底面: {out}"
        assert seen == {"full", "lateral"}, f"未覆盖全表面积/侧面积: {seen}"

    def test_cylinder_volume(self):
        for _ in range(SAMPLES):
            out = math_problem({"kind": "cylinder_volume"})
            m = re.search(r"底面半径是 (\d+) 厘米，高是 (\d+) 厘米", _question(out))
            assert m, _question(out)
            r, h = int(m.group(1)), int(m.group(2))
            assert _answer(out) == f"{_dec(self._PI * r * r * h)} 立方厘米", out

    def test_cone_volume_is_one_third_of_cylinder(self):
        """圆锥体积 = 同底同高圆柱的 1/3 —— 六年级唯一易混的体积关系。"""
        for _ in range(SAMPLES):
            out = math_problem({"kind": "cone_volume"})
            m = re.search(r"底面半径是 (\d+) 厘米，高是 (\d+) 厘米", _question(out))
            assert m, _question(out)
            r, h = int(m.group(1)), int(m.group(2))
            cylinder = self._PI * r * r * h
            assert _answer(out) == f"{_dec(cylinder / 3)} 立方厘米", out
            assert "1/3" in out, f"解析必须写明乘 1/3: {out}"


class TestWordFraction:
    """分数应用题：已知整体求部分用乘法，已知部分求整体用除法。"""

    def test_forward_and_reverse(self):
        seen = set()
        for _ in range(SAMPLES):
            out = math_problem({"kind": "word_fraction"})
            q, ans = _question(out), _answer(out)
            fwd = re.search(r"共 (\d+) ([^，]+)，小明\S+了\S+的 (\d+)/(\d+)，", q)
            if fwd:
                seen.add("forward")
                whole, unit, a, b = int(fwd.group(1)), fwd.group(2), int(fwd.group(3)), int(fwd.group(4))
                assert ans == f"{_dec(Fraction(whole * a, b))} {unit}", out
                assert "用乘法" in out, out
                continue
            rev = re.search(r"小明\S+了\S+的 (\d+)/(\d+)，正好是 (\d+) ([^，]+)，", q)
            assert rev, q
            seen.add("reverse")
            a, b, part, unit = int(rev.group(1)), int(rev.group(2)), int(rev.group(3)), rev.group(4)
            assert ans == f"{_dec(Fraction(part * b, a))} {unit}", out
            assert "用除法" in out, out
        assert seen == {"forward", "reverse"}, f"未覆盖两种问法: {seen}"

    def test_fraction_operand_is_reduced(self):
        for _ in range(SAMPLES):
            q = _question(math_problem({"kind": "word_fraction"}))
            m = re.search(r"的 (\d+)/(\d+)，", q)
            assert m, q
            assert gcd(int(m.group(1)), int(m.group(2))) == 1, q


class TestNegativeNumber:
    def test_compare_variant(self):
        seen = False
        for _ in range(SAMPLES):
            out = math_problem({"kind": "negative_number"})
            q, ans = _question(out), _answer(out)
            m = re.search(r"在 (.+) 这四个数中，最大的数是", q)
            if not m:
                continue
            seen = True
            nums = [int(x) for x in re.findall(r"-?\d+", m.group(1))]
            assert len(nums) == 4, q
            assert min(nums) < 0 < max(nums), f"比大小题必须同时含正数与负数: {q}"
            assert ans == f"最大 {max(nums)}，最小 {min(nums)}", out
            assert "负号后面的数越大" in out, f"反直觉点必须点破: {out}"
        assert seen, "40 次抽样未覆盖比大小分支"

    def test_meaning_variant(self):
        seen = False
        for _ in range(SAMPLES):
            out = math_problem({"kind": "negative_number"})
            q, ans = _question(out), _answer(out)
            m = re.search(r"如果把(\S+) (\d+) (\S+)记作 \+(\d+) (\S+)，那么(\S+) (\d+) (\S+)记作（[^）]*）。", q)
            if not m:
                continue
            seen = True
            pos, a, unit, a2, unit2, neg, b, unit3 = m.groups()
            assert a == a2, f"同向的两次表述数值必须一致: {q}"
            assert unit == unit2 == unit3, q
            assert pos != neg, q
            assert ans == f"-{b} {unit}", out
            assert "相反意义" in out, out
        assert seen, "40 次抽样未覆盖意义表示分支"
