"""数学计算 — sympy 精确运算（治 LLM 心算必错）。

模型不可信任的算术/方程/微积分，一律通过本模块做确定性计算。
"""

import math
from typing import Any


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
            # 限 12 位有效数字后抹尾零：sympy 的 Float 会打印成
            # `30.0000000000000`，裸串进上下文易被照抄。
            val = expr.evalf(12)
            return f"[math] {expression} = {_trim_decimal(str(val))}"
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
        val = sp.sympify(answer).evalf(12)
        return f"[verify] 数值化结果: {answer} = {_trim_decimal(str(val))}"
    except Exception as e:  # noqa: BLE001
        return f"[verify-error] 验证异常: {e}"


# ═══════════════════════════════════════════════════════════════════════
# 小学六年级口径：π 取值、答案形态、单位进率
# ═══════════════════════════════════════════════════════════════════════
# 这三条是小学与中学的分界线，错一个孩子学到的就是错的；而且比 LLM 幻觉更
# 隐蔽——因为它看起来"很精确"（`314/25`、`3.14159…` 都像是算对了，其实不是）。
# 故集中在此，由 math-bench.json 的边界用例锁死。

PI_TEXT = "3.14"  # 教材/考试口径的 π 写法（解析文本用）


def _pi(sp):
    """π 的精确有理数形式 314/100。

    小学一律按 3.14 计算：`sp.pi` 会得到 `3.14159265358979…` 的精确/符号形式，
    与教材答案不一致；而 `314/100` 参与后续计算不丢精度，结果又能化简成
    干净的有限小数（如 2×3.14×3 = 18.84）。
    """
    return sp.Rational(314, 100)


def _decimal_str(value, max_digits: int = 6) -> str:
    """精确有理数 → 十进制字符串（整除写整数，否则去尾零）。

    纯整数运算，不经 float，避免浮点尾差；除不尽时返回带 `…` 的字符串而
    **不静默截断**（截断会产出看起来正常、实际错误的答案）。
    圆类题在 π=3.14 下必定除得尽（分母必整除 10 的幂），故 `…` 只作哨兵。
    """
    p = int(getattr(value, "p", value))
    q = int(getattr(value, "q", 1))
    if q == 0:
        return str(value)
    sign = "-" if (p < 0) != (q < 0) else ""
    p, q = abs(p), abs(q)
    whole, rem = divmod(p, q)
    if rem == 0:
        return f"{sign}{whole}"
    digits = ""
    for _ in range(max_digits):
        rem *= 10
        digits += str(rem // q)
        rem %= q
        if rem == 0:
            return f"{sign}{whole}.{digits}"
    return f"{sign}{whole}.{digits}…"


def _trim_decimal(text: str) -> str:
    """去掉数值字符串的尾零与裸小数点（`30.0000000000000` → `30`）。

    sympy 的 `Float` 打印带固定有效位（`Rational(30).evalf()` 得
    `30.0000000000000`），科学计数法原样保留。这个字符串会原样进模型
    上下文，孩子有可能照抄，故在出口统一抹平。
    """
    if "e" in text or "E" in text or "." not in text:
        return text
    trimmed = text.rstrip("0").rstrip(".")
    return trimmed or "0"


def _ratio_str(sp, a: int, b: int) -> str:
    """比的化简结果写成 `a:b`（小学不写分数形式，也不转小数）。"""
    g = sp.gcd(a, b) or 1
    return f"{a // g}:{b // g}"


def _proper_fraction(random) -> tuple[int, int]:
    """生成既约真分数的 (分子, 分母)。

    题面里的分数必须是既约的：`1/2 × 2/4` 这种写法在教材里不出现，
    会让人以为题目出错了（约分本身是考点，不该作为题面的噪声）。
    """
    while True:
        b = random.randint(2, 9)
        a = random.randint(1, b - 1)
        if math.gcd(a, b) == 1:
            return a, b


# 单位进率表：面积 100、体积 1000 是六年级最易错处，必须按类目硬编码。
_UNIT_RATES: tuple[tuple[str, str, str, int], ...] = (
    ("长度", "千米", "米", 1000),
    ("长度", "米", "分米", 10),
    ("长度", "米", "厘米", 100),
    ("长度", "厘米", "毫米", 10),
    ("面积", "平方米", "平方分米", 100),
    ("面积", "平方分米", "平方厘米", 100),
    ("面积", "平方米", "平方厘米", 10000),
    ("面积", "公顷", "平方米", 10000),
    ("体积", "立方米", "立方分米", 1000),
    ("体积", "立方分米", "立方厘米", 1000),
    ("容积", "升", "毫升", 1000),
    ("容积", "立方分米", "毫升", 1000),
    ("质量", "吨", "千克", 1000),
    ("质量", "千克", "克", 1000),
    ("时间", "时", "分", 60),
    ("时间", "分", "秒", 60),
)

# 出题可用的 kind 全集（未知 kind 的提示与工具描述共用一份，避免两处漂移）
PROBLEM_KINDS: tuple[str, ...] = (
    "linear",
    "quadratic",
    "fraction",
    "percent",
    "arithmetic",
    "frac_mul",
    "frac_div",
    "ratio_simplify",
    "circle_circumference",
    "circle_area",
    "unit_convert",
)


def math_problem(args: dict[str, Any]) -> str:
    """模板出题 + 程序化预生成答案：保证题目可解、答案正确（不依赖模型心算）。

    count 可一次出多题（默认 1，上限 10）——一组练习不必再逐题调用。
    """
    try:
        sp = _sympy()
    except RuntimeError as e:
        return f"[math-error] {e}（请先 pip install sympy）"
    kind = str(args.get("kind", "linear") or "linear")
    level = args.get("level", "junior")
    try:
        count = int(args.get("count", 1))
    except (TypeError, ValueError):
        count = 1  # 模型传非法值时钳回默认，不让工具调用报错
    count = max(1, min(count, 10))
    if kind not in PROBLEM_KINDS:
        return f"未知题型: {kind}（可选 {'/'.join(PROBLEM_KINDS)}）"
    blocks = []
    for i in range(count):
        block = _make_one_problem(sp, kind, level)
        blocks.append(f"[第 {i + 1} 题]\n{block}" if count > 1 else block)
    return "\n\n".join(blocks)


def _make_one_problem(sp, kind: str, level: str) -> str:
    """单个题目的模板实现。所有答案均由程序算出，解析随计算过程生成。"""
    import random

    x = sp.Symbol("x")

    if kind == "linear":
        a = random.randint(1, 9) if level == "junior" else random.randint(2, 20)
        b = random.randint(1, 9)
        # ax + b = c → x = (c-b)/a，要求整除。有界重试 + 兜底直构，避免无界递归
        c = None
        for _ in range(50):
            cand = random.randint(1, 30)
            if (cand - b) % a == 0:
                c = cand
                break
        if c is None:
            c = b + a * random.randint(1, 5)
        root = sp.Rational(c - b, a)
        statement = f"解方程 {a}x + {b} = {c}"
        solution = f"{a}x = {c} - {b} = {c - b} → x = {c - b} ÷ {a} = {root}"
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
        # 题目自身必须可约，否则「化简分数」是道空题
        x = random.randint(1, 8)
        y = random.randint(x + 1, 9)
        g = random.randint(2, 9)
        n, d = g * x, g * y
        real_g = sp.gcd(n, d) or 1
        return (
            f"【题目】化简分数 {n}/{d}\n"
            f"【标准答案】{sp.Rational(n, d)}\n"
            f"【解析】分子分母同时除以最大公约数 {real_g}："
            f"{n}÷{real_g} = {n // real_g}，{d}÷{real_g} = {d // real_g}，"
            f"得 {sp.Rational(n, d)}"
        )
    if kind == "percent":
        base = random.randint(20, 500)
        pct = random.randint(5, 90)
        val = sp.Rational(base * pct, 100)
        # 百分数的答案按教材习惯写十进制（38.16），不写 954/25
        return (
            f"【题目】求 {base} 的 {pct}%\n"
            f"【标准答案】{_decimal_str(val)}\n"
            f"【解析】{base} × {pct}% = {base} × {pct}/100 = {base * pct} ÷ 100 = {_decimal_str(val)}"
        )
    if kind == "arithmetic":
        a, b = random.randint(10, 999), random.randint(10, 999)
        op = random.choice(["+", "-", "×"])
        val = {"+": a + b, "-": a - b, "×": a * b}[op]
        return f"【题目】计算 {a} {op} {b}\n【标准答案】{val}\n【解析】{a} {op} {b} = {val}"

    # ---------- 六年级（人教六上/六下）----------

    if kind == "frac_mul":
        a, b = _proper_fraction(random)
        c, d = _proper_fraction(random)
        num, den = a * c, b * d
        g = sp.gcd(num, den) or 1
        prod = sp.Rational(num, den)
        tail = f"（约去最大公约数 {g}）" if g != 1 else "（已是最简分数）"
        return (
            f"【题目】计算 {a}/{b} × {c}/{d}\n"
            f"【标准答案】{prod}\n"
            f"【解析】分数乘分数：分子相乘、分母相乘 = ({a}×{c})/({b}×{d}) = {num}/{den}{tail}"
        )
    if kind == "frac_div":
        a, b = _proper_fraction(random)
        c, d = _proper_fraction(random)
        num, den = a * d, b * c
        g = sp.gcd(num, den) or 1
        quot = sp.Rational(num, den)
        tail = f"（约去最大公约数 {g}）" if g != 1 else "（已是最简分数）"
        return (
            f"【题目】计算 {a}/{b} ÷ {c}/{d}\n"
            f"【标准答案】{quot}\n"
            f"【解析】除以一个数等于乘它的倒数：{a}/{b} ÷ {c}/{d} = {a}/{b} × {d}/{c} "
            f"= ({a}×{d})/({b}×{c}) = {num}/{den}{tail}"
        )
    if kind == "ratio_simplify":
        m, n = random.randint(1, 9), random.randint(1, 9)
        while m == n:
            n = random.randint(1, 9)
        k = random.choice([2, 3, 4, 5, 6, 8, 9, 10, 12])
        a, b = m * k, n * k
        g = sp.gcd(a, b) or 1
        return (
            f"【题目】化简比 {a}:{b}\n"
            f"【标准答案】{_ratio_str(sp, a, b)}\n"
            f"【解析】前项与后项同时除以最大公因数 {g}：{a}÷{g} : {b}÷{g} = {a // g}:{b // g}"
        )
    if kind == "circle_circumference":
        r = random.randint(1, 10)
        if random.random() < 0.5:
            d = 2 * r
            val = _pi(sp) * d
            statement = f"一个圆的直径是 {d} 厘米，求它的周长"
            formula = f"C = πd = {PI_TEXT} × {d}"
        else:
            val = 2 * _pi(sp) * r
            statement = f"一个圆的半径是 {r} 厘米，求它的周长"
            formula = f"C = 2πr = 2 × {PI_TEXT} × {r}"
        return (
            f"【题目】{statement}\n"
            f"【标准答案】{_decimal_str(val)} 厘米\n"
            f"【解析】{formula} = {_decimal_str(val)}（厘米）。π 取 {PI_TEXT}。"
        )
    if kind == "circle_area":
        r = random.randint(1, 10)
        val = _pi(sp) * r * r
        return (
            f"【题目】一个圆的半径是 {r} 厘米，求它的面积\n"
            f"【标准答案】{_decimal_str(val)} 平方厘米\n"
            f"【解析】S = πr² = {PI_TEXT} × {r}² = {PI_TEXT} × {r * r} "
            f"= {_decimal_str(val)}（平方厘米）。π 取 {PI_TEXT}。"
        )
    if kind == "unit_convert":
        cat, big, small, rate = random.choice(_UNIT_RATES)
        k = random.choice([1, 2, 3, 4, 5, 6, 8, 12, 15, 25, 35, 45, 60])
        d = random.choice([1, 2, 4, 5, 10])
        value = sp.Rational(k, d)
        val = value * rate
        return (
            f"【题目】{_decimal_str(value)} {big} = ( ) {small}\n"
            f"【标准答案】{_decimal_str(val)}\n"
            f"【解析】{cat}单位进率：1 {big} = {rate} {small}，"
            f"故 {_decimal_str(value)} × {rate} = {_decimal_str(val)}（{small}）"
        )
    return f"未知题型: {kind}（可选 {'/'.join(PROBLEM_KINDS)}）"
