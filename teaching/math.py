"""数学计算 — sympy 精确运算（治 LLM 心算必错）。

模型不可信任的算术/方程/微积分，一律通过本模块做确定性计算。

出题部分（`math_problem`）走「kind → 生成函数」注册表，`KIND_GROUPS` 是
kind 全集与分组的单一来源：新增题型只需 `@_kind(...)` 注册并在 `KIND_GROUPS`
里登记，`PROBLEM_KINDS` 与工具 schema 自动跟上（有测试锁死双向一致）。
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


def _retry(rnd, make, ok, tries: int = 80):
    """有界重试：反复调 `make()` 直到 `ok(候选)` 通过，超限返回最后一次。

    小学题的答案必须是"干净"的（分母小、除得尽、能整除），但干净是**筛**
    出来的而不是算出来的——所以用有界重试而不是无界 `while`：参数空间太窄
    时无界循环会挂死，有界至少能退化出一个可用的题面。
    """
    last = None
    for _ in range(tries):
        last = make()
        if ok(last):
            return last
    return last


# ── 单位进率表 ──
# 面积 100、体积 1000 是六年级最易错处，必须按类目硬编码。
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

# ── 折扣：折数 → 中文写法 + 乘数（八折 = 8/10、八五折 = 85/100）──
_DISCOUNTS: tuple[tuple[str, int, int], ...] = (
    ("五折", 5, 10),
    ("六折", 6, 10),
    ("七折", 7, 10),
    ("七五折", 75, 100),
    ("八折", 8, 10),
    ("八五折", 85, 100),
    ("九折", 9, 10),
    ("九五折", 95, 100),
)

# 年利率按 0.25% 为一档（÷4），配 400 的整数倍本金 → 利息必为整数
_INTEREST_RATE_QUARTERS: tuple[int, ...] = (9, 10, 11, 12, 13, 14, 15, 16, 17, 18)

_TAX_RATES: tuple[int, ...] = (3, 5, 6, 10, 13, 17, 20, 25)

# 比例尺后项只取 10 万的整数倍：保证「厘米 → 千米」换算恰好整除
_SCALE_DENOMS: tuple[int, ...] = (100000, 200000, 500000, 1000000)

# 按比分配的题面语境：(物体, 量词, 分配对象量词)
_SHARE_CONTEXTS: tuple[tuple[str, str, str], ...] = (
    ("棵树苗", "棵", "班"),
    ("本图书", "本", "书架"),
    ("个苹果", "个", "小组"),
    ("千克大米", "千克", "食堂"),
)

_SHARE_NAMES: tuple[str, ...] = ("甲", "乙", "丙")

# 分数应用题语境：(事物, 量词, 整体的说法, 动作)
_WORD_FRACTION_CONTEXTS: tuple[tuple[str, str, str, str], ...] = (
    ("一本书", "页", "全书", "看"),
    ("一袋大米", "千克", "这袋大米", "吃"),
    ("一根绳子", "米", "这根绳子", "用去"),
    ("一批货物", "吨", "这批货物", "运走"),
    ("一块地", "公顷", "这块地", "种"),
)

# 负数意义题的正反方向对照：(正方向, 反方向, 单位)
_NEG_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("向东走", "向西走", "米"),
    ("收入", "支出", "元"),
    ("存入", "取出", "元"),
    ("上升", "下降", "米"),
    ("高于海平面", "低于海平面", "米"),
)

_NEG_AMOUNTS: tuple[int, ...] = (20, 30, 40, 50, 60, 80, 100, 120, 150, 200, 250, 300, 400, 500)


# ═══════════════════════════════════════════════════════════════════════
# 出题器注册表
# ═══════════════════════════════════════════════════════════════════════
# 原先是 `_make_one_problem` 里一长串 `if kind == ...`。扩到 25 个题型后，
# if 链既难定位也难单测，故改为注册表。生成函数签名固定为
# `(sp, rnd, level) -> str`，且必须自带【题目】【标准答案】【解析】三段。

_PROBLEM_GENERATORS: dict[str, Any] = {}


def _kind(name: str):
    """把一个函数登记为某个 kind 的出题器。"""
    def deco(fn):
        _PROBLEM_GENERATORS[name] = fn
        return fn
    return deco


def math_problem(args: dict[str, Any]) -> str:
    """模板出题 + 程序化预生成答案：保证题目可解、答案正确（不依赖模型心算）。

    count 可一次出多题（默认 1，上限 10）——一组练习不必再逐题调用。
    """
    import random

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
        return f"未知题型: {kind}（可选：{kinds_catalog()}）"
    blocks = []
    for i in range(count):
        block = _PROBLEM_GENERATORS[kind](sp, random, level)
        blocks.append(f"[第 {i + 1} 题]\n{block}" if count > 1 else block)
    return "\n\n".join(blocks)


# ═══════════════════════════════════════════════════════════════════════
# 通用模板
# ═══════════════════════════════════════════════════════════════════════


@_kind("linear")
def _gen_linear(sp, rnd, level) -> str:
    a = rnd.randint(1, 9) if level == "junior" else rnd.randint(2, 20)
    b = rnd.randint(1, 9)
    # ax + b = c → x = (c-b)/a，要求整除。有界重试 + 兜底直构，避免无界递归
    c = None
    for _ in range(50):
        cand = rnd.randint(1, 30)
        if (cand - b) % a == 0:
            c = cand
            break
    if c is None:
        c = b + a * rnd.randint(1, 5)
    root = sp.Rational(c - b, a)
    statement = f"解方程 {a}x + {b} = {c}"
    solution = f"{a}x = {c} - {b} = {c - b} → x = {c - b} ÷ {a} = {root}"
    return f"【题目】{statement}\n【标准答案】x = {root}\n【解析】{solution}"


@_kind("quadratic")
def _gen_quadratic(sp, rnd, level) -> str:
    x = sp.Symbol("x")
    r1, r2 = rnd.randint(1, 9), rnd.randint(1, 9)
    if r1 == r2:
        r2 += 1
    a = rnd.randint(1, 3)
    b, c = -(r1 + r2) * a, r1 * r2 * a
    statement = f"解方程 {a}x² {'+ ' if b >= 0 else '- '}{abs(b)}x {'+ ' if c >= 0 else '- '}{abs(c)} = 0"
    roots = sorted(sp.solve(a * x**2 + b * x + c, x))
    return f"【题目】{statement}\n【标准答案】x = {' 或 '.join(str(r) for r in roots)}\n【解析】因式分解: {a}(x-{r1})(x-{r2}) = 0"


@_kind("fraction")
def _gen_fraction(sp, rnd, level) -> str:
    # 题目自身必须可约，否则「化简分数」是道空题
    x = rnd.randint(1, 8)
    y = rnd.randint(x + 1, 9)
    g = rnd.randint(2, 9)
    n, d = g * x, g * y
    real_g = sp.gcd(n, d) or 1
    return (
        f"【题目】化简分数 {n}/{d}\n"
        f"【标准答案】{sp.Rational(n, d)}\n"
        f"【解析】分子分母同时除以最大公约数 {real_g}："
        f"{n}÷{real_g} = {n // real_g}，{d}÷{real_g} = {d // real_g}，"
        f"得 {sp.Rational(n, d)}"
    )


@_kind("percent")
def _gen_percent(sp, rnd, level) -> str:
    base = rnd.randint(20, 500)
    pct = rnd.randint(5, 90)
    val = sp.Rational(base * pct, 100)
    # 百分数的答案按教材习惯写十进制（38.16），不写 954/25
    return (
        f"【题目】求 {base} 的 {pct}%\n"
        f"【标准答案】{_decimal_str(val)}\n"
        f"【解析】{base} × {pct}% = {base} × {pct}/100 = {base * pct} ÷ 100 = {_decimal_str(val)}"
    )


@_kind("arithmetic")
def _gen_arithmetic(sp, rnd, level) -> str:
    a, b = rnd.randint(10, 999), rnd.randint(10, 999)
    op = rnd.choice(["+", "-", "×"])
    val = {"+": a + b, "-": a - b, "×": a * b}[op]
    return f"【题目】计算 {a} {op} {b}\n【标准答案】{val}\n【解析】{a} {op} {b} = {val}"


# ═══════════════════════════════════════════════════════════════════════
# 六上 · 分数（第 1 / 3 单元）
# ═══════════════════════════════════════════════════════════════════════


@_kind("frac_mul")
def _gen_frac_mul(sp, rnd, level) -> str:
    a, b = _proper_fraction(rnd)
    c, d = _proper_fraction(rnd)
    num, den = a * c, b * d
    g = sp.gcd(num, den) or 1
    prod = sp.Rational(num, den)
    tail = f"（约去最大公约数 {g}）" if g != 1 else "（已是最简分数）"
    return (
        f"【题目】计算 {a}/{b} × {c}/{d}\n"
        f"【标准答案】{prod}\n"
        f"【解析】分数乘分数：分子相乘、分母相乘 = ({a}×{c})/({b}×{d}) = {num}/{den}{tail}"
    )


@_kind("frac_div")
def _gen_frac_div(sp, rnd, level) -> str:
    a, b = _proper_fraction(rnd)
    c, d = _proper_fraction(rnd)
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


@_kind("frac_mixed")
def _gen_frac_mixed(sp, rnd, level) -> str:
    """分数四则混合：考运算顺序（先乘除后加减 / 有括号先算括号）。

    旧版填空式题型没有这一档，而它是六上第 1、3 单元的收口考点——
    学生错的从来不是分数运算本身，是「先算哪一步」。
    """
    bracketed = rnd.random() < 0.5

    def make():
        return (*_proper_fraction(rnd), *_proper_fraction(rnd), *_proper_fraction(rnd))

    def ok(t):
        a, b, c, d, e, f = t
        left = sp.Rational(a, b) + sp.Rational(c, d)
        ans = left * sp.Rational(e, f) if bracketed else sp.Rational(a, b) + sp.Rational(c, d) * sp.Rational(e, f)
        # 分母超过 12 的答案虽然正确，对六年级是纯噪声
        return ans.q <= 12 and left.q <= 12

    a, b, c, d, e, f = _retry(rnd, make, ok)
    mul = sp.Rational(c, d) * sp.Rational(e, f)
    add = sp.Rational(a, b) + sp.Rational(c, d)
    if bracketed:
        q = f"({a}/{b} + {c}/{d}) × {e}/{f}"
        ans = add * sp.Rational(e, f)
        sol = (f"有括号先算括号：{a}/{b} + {c}/{d} = {add}；"
               f"再算乘法：{add} × {e}/{f} = {ans}")
    else:
        q = f"{a}/{b} + {c}/{d} × {e}/{f}"
        ans = sp.Rational(a, b) + mul
        sol = (f"先乘除后加减，先算乘法：{c}/{d} × {e}/{f} = {c * e}/{d * f} = {mul}；"
               f"再算加法：{a}/{b} + {mul} = {ans}")
    return f"【题目】计算 {q}\n【标准答案】{ans}\n【解析】{sol}"


@_kind("word_fraction")
def _gen_word_fraction(sp, rnd, level) -> str:
    """分数应用题：已知整体求部分（乘）/ 已知部分求整体（除）。

    这是六上分数乘除法最容易混的一对：两个方向用错运算是学生的典型错误，
    所以两种问法都要出，且解析里点明「求几分之几用乘法、已知几分之几是多少
    求整体用除法」。
    """
    thing, unit, whole_desc, verb = rnd.choice(_WORD_FRACTION_CONTEXTS)
    a, b = _proper_fraction(rnd)
    k = rnd.randint(2, 20)
    whole, part = b * k, a * k
    if rnd.random() < 0.5:
        return (
            f"【题目】{thing}共 {whole} {unit}，小明{verb}了{whole_desc}的 {a}/{b}，"
            f"{verb}了多少{unit}？\n"
            f"【标准答案】{part} {unit}\n"
            f"【解析】求一个数的几分之几是多少，用乘法：{whole} × {a}/{b} "
            f"= {whole * a}/{b} = {part}（{unit}）"
        )
    return (
        f"【题目】{thing}，小明{verb}了{whole_desc}的 {a}/{b}，正好是 {part} {unit}，"
        f"{whole_desc}共有多少{unit}？\n"
        f"【标准答案】{whole} {unit}\n"
        f"【解析】已知一个数的几分之几是多少，求这个数用除法：{part} ÷ {a}/{b} "
        f"= {part} × {b}/{a} = {whole}（{unit}）"
    )


# ═══════════════════════════════════════════════════════════════════════
# 六上 · 比（第 4 单元）
# ═══════════════════════════════════════════════════════════════════════


@_kind("ratio_simplify")
def _gen_ratio_simplify(sp, rnd, level) -> str:
    m, n = rnd.randint(1, 9), rnd.randint(1, 9)
    while m == n:
        n = rnd.randint(1, 9)
    k = rnd.choice([2, 3, 4, 5, 6, 8, 9, 10, 12])
    a, b = m * k, n * k
    g = sp.gcd(a, b) or 1
    return (
        f"【题目】化简比 {a}:{b}\n"
        f"【标准答案】{_ratio_str(sp, a, b)}\n"
        f"【解析】前项与后项同时除以最大公因数 {g}：{a}÷{g} : {b}÷{g} = {a // g}:{b // g}"
    )


@_kind("ratio_share")
def _gen_ratio_share(sp, rnd, level) -> str:
    """按比分配：总量 ÷ 总份数 = 每份，再按各自份数分。

    比必须是既约的（`2:4` 不是教材写法），且总量要能被总份数整除——
    六年级的按比分配一律要求整数份数，出成小数答案就超纲了。
    """
    parts_n = rnd.choice((2, 3))

    def make():
        ratio = [rnd.randint(1, 5) for _ in range(parts_n)]
        g = ratio[0]
        for r in ratio[1:]:
            g = math.gcd(g, r)
        return [r // g for r in ratio]

    def ok(ratio):
        return sum(ratio) >= 3 and len(set(ratio)) > 1

    ratio = _retry(rnd, make, ok)
    total_parts = sum(ratio)
    obj, unit, who = rnd.choice(_SHARE_CONTEXTS)
    per = rnd.randint(2, 30)
    total = per * total_parts
    shares = [per * r for r in ratio]
    names = _SHARE_NAMES[:parts_n]
    ratio_text = ":".join(str(r) for r in ratio)
    who_text = f"{'、'.join(names)}两个{who}" if parts_n == 2 else f"{'、'.join(names)}三个{who}"
    answer = "，".join(f"{n} {s} {unit}" for n, s in zip(names, shares))
    steps = "；".join(f"{n} = {per} × {r} = {s}（{unit}）" for n, r, s in zip(names, ratio, shares))
    return (
        f"【题目】有 {total} {obj}，按 {ratio_text} 分给{who_text}，"
        f"各分得多少{unit}？\n"
        f"【标准答案】{answer}\n"
        f"【解析】总份数 = {' + '.join(str(r) for r in ratio)} = {total_parts}；"
        f"每份 = {total} ÷ {total_parts} = {per}（{unit}）；{steps}"
    )


# ═══════════════════════════════════════════════════════════════════════
# 六上 · 圆（第 5 单元）
# ═══════════════════════════════════════════════════════════════════════


@_kind("circle_circumference")
def _gen_circle_circumference(sp, rnd, level) -> str:
    r = rnd.randint(1, 10)
    if rnd.random() < 0.5:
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


@_kind("circle_area")
def _gen_circle_area(sp, rnd, level) -> str:
    r = rnd.randint(1, 10)
    val = _pi(sp) * r * r
    return (
        f"【题目】一个圆的半径是 {r} 厘米，求它的面积\n"
        f"【标准答案】{_decimal_str(val)} 平方厘米\n"
        f"【解析】S = πr² = {PI_TEXT} × {r}² = {PI_TEXT} × {r * r} "
        f"= {_decimal_str(val)}（平方厘米）。π 取 {PI_TEXT}。"
    )


@_kind("ring_area")
def _gen_ring_area(sp, rnd, level) -> str:
    """圆环面积：S = π(R² − r²)。

    学生最常见的错法是先各自算圆面积再相减时把 π 抄错一次，故解析里
    显式走「先算 R² − r²，再统一乘 π」这条更稳的路径。
    """
    r = rnd.randint(1, 10)
    R = r + rnd.randint(1, 4)
    diff = R * R - r * r
    val = _pi(sp) * diff
    return (
        f"【题目】一个圆环，外圆半径是 {R} 厘米，内圆半径是 {r} 厘米，求这个圆环的面积\n"
        f"【标准答案】{_decimal_str(val)} 平方厘米\n"
        f"【解析】S = π(R² - r²) = {PI_TEXT} × ({R}² - {r}²) = {PI_TEXT} × ({R * R} - {r * r}) "
        f"= {PI_TEXT} × {diff} = {_decimal_str(val)}（平方厘米）。π 取 {PI_TEXT}。"
    )


# ═══════════════════════════════════════════════════════════════════════
# 六上 · 百分数（第 6 单元）
# ═══════════════════════════════════════════════════════════════════════


@_kind("percent_change")
def _gen_percent_change(sp, rnd, level) -> str:
    """求一个数比另一个数多/少百分之几：(a − b) ÷ b × 100%。

    参数按「基准数必须是 100/gcd(p,100) 的倍数」构造，保证百分数恰好是整数——
    若非整数（如 33.3%），六年级还没学循环小数，题就废了。
    """
    pct = rnd.choice((5, 10, 12, 15, 20, 25, 35, 40, 45, 50, 60, 75, 80, 85))
    step = 100 // math.gcd(pct, 100)
    base = step * rnd.randint(2, 10)
    delta = base * pct // 100
    more = rnd.random() < 0.5
    other = base + delta if more else base - delta
    word = "多" if more else "少"
    # 「多」取（甲-乙），「少」取（乙-甲）：教材口径下这个差一律是正数。
    # 曾一律写成（甲-乙），于是「少」的解析印出 `-6 ÷ 40 × 100% = 15%` ——
    # 算式与结果自相矛盾，而答案本身是对的，最难被发现。
    diff_expr = f"({other} - {base})" if more else f"({base} - {other})"
    return (
        f"【题目】甲数是 {other}，乙数是 {base}，甲数比乙数{word}百分之几？\n"
        f"【标准答案】{pct}%\n"
        f"【解析】求甲数比乙数{word}百分之几，就是求{word}的部分占乙数的百分之几："
        f"{diff_expr} ÷ {base} × 100% = {delta} ÷ {base} × 100% = {pct}%"
    )


# ═══════════════════════════════════════════════════════════════════════
# 六下 · 负数（第 1 单元）
# ═══════════════════════════════════════════════════════════════════════


@_kind("negative_number")
def _gen_negative_number(sp, rnd, level) -> str:
    """负数的意义与大小比较。纯文本题，真值靠顺序比较得到。

    两个负数比大小时「负号后面的数越大，这个负数反而越小」是六年级的
    第一个反直觉点，解析必须点破。
    """
    if rnd.random() < 0.5:
        nums = rnd.sample(range(-15, 0), 2) + rnd.sample(range(1, 16), 2)
        rnd.shuffle(nums)
        ordered = sorted(nums)
        return (
            f"【题目】在 {'、'.join(str(n) for n in nums)} 这四个数中，"
            f"最大的数是（　），最小的数是（　）。\n"
            f"【标准答案】最大 {max(nums)}，最小 {min(nums)}\n"
            f"【解析】负数小于 0，也小于任何正数；两个负数比大小，负号后面的数越大，"
            f"这个负数反而越小。从小到大排列：{' < '.join(str(n) for n in ordered)}，"
            f"所以最大的是 {max(nums)}，最小的是 {min(nums)}。"
        )
    pos, neg, unit = rnd.choice(_NEG_PAIRS)
    a, b = rnd.choice(_NEG_AMOUNTS), rnd.choice(_NEG_AMOUNTS)
    return (
        f"【题目】如果把{pos} {a} {unit}记作 +{a} {unit}，"
        f"那么{neg} {b} {unit}记作（　）。\n"
        f"【标准答案】-{b} {unit}\n"
        f"【解析】{pos}与{neg}是具有相反意义的量：规定{pos}为正，"
        f"则{neg}就用负数表示，故记作 -{b} {unit}。"
    )


# ═══════════════════════════════════════════════════════════════════════
# 六下 · 百分数（二）：折扣 / 利息 / 税率（第 2 单元）
# ═══════════════════════════════════════════════════════════════════════


@_kind("discount")
def _gen_discount(sp, rnd, level) -> str:
    """折扣：正求现价 / 反求原价。

    原价取 20 的整数倍 —— 这样 75% / 85% / 95% 这些折数乘上去也必然是整数，
    避免出现「现价 63.75 元」这类超出口算范围的答案。
    """
    name, num, den = rnd.choice(_DISCOUNTS)
    rate = sp.Rational(num, den)
    price = 20 * rnd.randint(5, 60)
    pay = sp.Rational(price) * rate
    if rnd.random() < 0.5:
        return (
            f"【题目】一件商品原价 {price} 元，现在打{name}出售，现价是多少元？\n"
            f"【标准答案】{_decimal_str(pay)} 元\n"
            f"【解析】{name}就是原价的 {_decimal_str(rate)}；现价 = 原价 × {_decimal_str(rate)} "
            f"= {price} × {_decimal_str(rate)} = {_decimal_str(pay)}（元）"
        )
    return (
        f"【题目】一件商品打{name}出售，售价是 {_decimal_str(pay)} 元，"
        f"这件商品的原价是多少元？\n"
        f"【标准答案】{price} 元\n"
        f"【解析】{name}就是原价的 {_decimal_str(rate)}；原价 = 现价 ÷ {_decimal_str(rate)} "
        f"= {_decimal_str(pay)} ÷ {_decimal_str(rate)} = {price}（元）"
    )


@_kind("interest")
def _gen_interest(sp, rnd, level) -> str:
    """利息 = 本金 × 年利率 × 时间（教材口径，不扣利息税）。

    本金取 400 的整数倍、利率取 0.25% 的整数倍，两者相乘必为整数：
    否则利息会出现 78.375 这种数，孩子算完也不确定对不对。
    """
    principal = 400 * rnd.randint(5, 25)
    rate = sp.Rational(rnd.choice(_INTEREST_RATE_QUARTERS), 4)
    years = rnd.choice((1, 2, 3, 5))
    interest = sp.Rational(principal) * rate / 100 * years
    head = (f"小明的爸爸把 {principal} 元存入银行，存期 {years} 年，"
            f"年利率是 {_decimal_str(rate)}%。")
    calc = (f"利息 = 本金 × 年利率 × 时间 = {principal} × {_decimal_str(rate)}% × {years} "
            f"= {_decimal_str(interest)}（元）")
    if rnd.random() < 0.5:
        return (
            f"【题目】{head}到期时一共可以取回多少元？\n"
            f"【标准答案】{_decimal_str(principal + interest)} 元\n"
            f"【解析】{calc}；一共取回 = 本金 + 利息 = {principal} + {_decimal_str(interest)} "
            f"= {_decimal_str(principal + interest)}（元）"
        )
    return (
        f"【题目】{head}到期时可得利息多少元？\n"
        f"【标准答案】{_decimal_str(interest)} 元\n"
        f"【解析】{calc}"
    )


@_kind("tax")
def _gen_tax(sp, rnd, level) -> str:
    """税率（正求 / 反求应纳税额）与成数（增产 / 减产）。

    营业额取 100 的整数倍以保证税额为整数；成数题的量取 10 的整数倍，
    使「增产 c 成」= 乘 (10+c)/10 恰好整除。
    """
    variant = rnd.choice(("tax", "tax_reverse", "cheng", "cheng_reverse"))
    rate = rnd.choice(_TAX_RATES)
    turnover = 100 * rnd.randint(20, 300)
    tax = sp.Rational(turnover) * rate / 100
    month = rnd.choice(("三", "四", "五", "六", "七", "八", "九", "十"))
    if variant == "tax":
        return (
            f"【题目】一家饭店{month}月份的营业额是 {turnover} 元。如果按营业额的 {rate}% "
            f"缴纳营业税，这家饭店{month}月份应缴纳营业税多少元？\n"
            f"【标准答案】{_decimal_str(tax)} 元\n"
            f"【解析】应纳税额 = 营业额 × 税率 = {turnover} × {rate}% "
            f"= {turnover} × {rate} ÷ 100 = {_decimal_str(tax)}（元）"
        )
    if variant == "tax_reverse":
        return (
            f"【题目】一家饭店{month}月份缴纳营业税 {_decimal_str(tax)} 元。如果按营业额的 "
            f"{rate}% 缴纳营业税，这家饭店{month}月份的营业额是多少元？\n"
            f"【标准答案】{turnover} 元\n"
            f"【解析】营业额 = 应纳税额 ÷ 税率 = {_decimal_str(tax)} ÷ {rate}% "
            f"= {_decimal_str(tax)} × 100 ÷ {rate} = {turnover}（元）"
        )
    cheng = rnd.randint(1, 5)
    up = rnd.random() < 0.5
    last = 10 * rnd.randint(2, 30)
    this = last * (10 + cheng) // 10 if up else last * (10 - cheng) // 10
    word = "增产" if up else "减产"
    expr = f"(1 + {cheng}/10)" if up else f"(1 - {cheng}/10)"
    factor = f"({10 + cheng})/10" if up else f"({10 - cheng})/10"
    if variant == "cheng":
        return (
            f"【题目】某村去年收稻谷 {last} 吨，今年比去年{word} {cheng} 成。"
            f"今年收稻谷多少吨？\n"
            f"【标准答案】{this} 吨\n"
            f"【解析】{cheng} 成 = {cheng * 10}%；今年 = 去年 × {expr} = {last} × {factor} "
            f"= {this}（吨）"
        )
    return (
        f"【题目】某村今年收稻谷 {this} 吨，比去年{word} {cheng} 成。"
        f"去年收稻谷多少吨？\n"
        f"【标准答案】{last} 吨\n"
        f"【解析】{cheng} 成 = {cheng * 10}%；去年 = 今年 ÷ {expr} = {this} × "
        f"{'10/' + str(10 + cheng) if up else '10/' + str(10 - cheng)} = {last}（吨）"
    )


# ═══════════════════════════════════════════════════════════════════════
# 六下 · 圆柱与圆锥（第 3 单元）
# ═══════════════════════════════════════════════════════════════════════


@_kind("cylinder_surface")
def _gen_cylinder_surface(sp, rnd, level) -> str:
    """圆柱表面积：侧面 + 两个底面；另出「通风管只算侧面」这一变式。

    通风管/水管的题型专治「表面积就一定是侧面积加两个底面积」的机械记忆。
    两种变式的尺寸范围分开取：圆柱可矮胖，通风管必须细长，否则题面看着就不像实物。
    """
    pi = _pi(sp)
    if rnd.random() < 0.5:
        r = rnd.randint(1, 6)
        h = rnd.randint(2, 10)
        side = 2 * pi * r * h
        base = pi * r * r
        total = side + 2 * base
        return (
            f"【题目】一个圆柱的底面半径是 {r} 厘米，高是 {h} 厘米，求它的表面积\n"
            f"【标准答案】{_decimal_str(total)} 平方厘米\n"
            f"【解析】侧面积 = 2πrh = 2 × {PI_TEXT} × {r} × {h} = {_decimal_str(side)}（平方厘米）；"
            f"底面积 = πr² = {PI_TEXT} × {r}² = {_decimal_str(base)}（平方厘米）；"
            f"表面积 = 侧面积 + 底面积 × 2 = {_decimal_str(side)} + {_decimal_str(base)} × 2 "
            f"= {_decimal_str(total)}（平方厘米）。π 取 {PI_TEXT}。"
        )
    r = rnd.randint(2, 5)
    h = rnd.randint(10, 40)
    side = 2 * pi * r * h
    return (
        f"【题目】做一节圆柱形通风管，它的底面半径是 {r} 厘米，长 {h} 厘米，"
        f"至少需要多少平方厘米的铁皮？\n"
        f"【标准答案】{_decimal_str(side)} 平方厘米\n"
        f"【解析】通风管没有底面，只需算侧面：侧面积 = 2πrh "
        f"= 2 × {PI_TEXT} × {r} × {h} = {_decimal_str(side)}（平方厘米）。π 取 {PI_TEXT}。"
    )


@_kind("cylinder_volume")
def _gen_cylinder_volume(sp, rnd, level) -> str:
    r = rnd.randint(1, 8)
    h = rnd.randint(2, 12)
    val = _pi(sp) * r * r * h
    return (
        f"【题目】一个圆柱的底面半径是 {r} 厘米，高是 {h} 厘米，求它的体积\n"
        f"【标准答案】{_decimal_str(val)} 立方厘米\n"
        f"【解析】V = πr²h = {PI_TEXT} × {r}² × {h} = {PI_TEXT} × {r * r} × {h} "
        f"= {_decimal_str(val)}（立方厘米）。π 取 {PI_TEXT}。"
    )


@_kind("cone_volume")
def _gen_cone_volume(sp, rnd, level) -> str:
    """圆锥体积 = 等底等高圆柱的 1/3。

    参数必须让 r²h 被 3 整除：否则 3.14×r²h÷3 落到无限小数，`_decimal_str`
    会吐 `…` 哨兵（等于承认答案不精确）。用有界重试 + 已知可行组合兜底。
    """
    def make():
        return rnd.randint(1, 8), rnd.randint(2, 12)

    def ok(t):
        return (t[0] * t[0] * t[1]) % 3 == 0

    r, h = _retry(rnd, make, ok)
    if (r * r * h) % 3:
        r, h = 3, 4  # 3²×4 = 36，36÷3 = 12，V = 3.14 × 12 = 37.68
    rrh = r * r * h
    val = _pi(sp) * rrh / 3
    return (
        f"【题目】一个圆锥的底面半径是 {r} 厘米，高是 {h} 厘米，求它的体积\n"
        f"【标准答案】{_decimal_str(val)} 立方厘米\n"
        f"【解析】V = 1/3 × πr²h = 1/3 × {PI_TEXT} × {r}² × {h} = 1/3 × {PI_TEXT} × {rrh} "
        f"= {PI_TEXT} × {rrh // 3} = {_decimal_str(val)}（立方厘米）。π 取 {PI_TEXT}。"
    )


# ═══════════════════════════════════════════════════════════════════════
# 六下 · 比例（第 4 单元）
# ═══════════════════════════════════════════════════════════════════════


@_kind("scale")
def _gen_scale(sp, rnd, level) -> str:
    """比例尺：图上 ↔ 实际。

    后项只取 10 万的整数倍，使「厘米 → 千米」换算恰好整除（1 千米 = 100000
    厘米）——否则实际距离会出 3.5 千米这类看着别扭的数。
    """
    den = rnd.choice(_SCALE_DENOMS)
    cm = rnd.randint(2, 20)
    real_cm = cm * den
    real_km = sp.Rational(real_cm, 100000)
    km_text = _decimal_str(real_km)
    variant = rnd.choice(("to_real", "to_map", "find_scale"))
    if variant == "to_real":
        return (
            f"【题目】在一幅比例尺是 1:{den} 的地图上，量得甲、乙两地的距离是 {cm} 厘米。"
            f"甲、乙两地的实际距离是多少千米？\n"
            f"【标准答案】{km_text} 千米\n"
            f"【解析】比例尺 1:{den} 表示图上 1 厘米相当于实际 {den} 厘米；"
            f"实际距离 = {cm} × {den} = {real_cm}（厘米）= {km_text} 千米"
        )
    if variant == "to_map":
        return (
            f"【题目】甲、乙两地的实际距离是 {km_text} 千米。在一幅比例尺是 1:{den} 的地图上，"
            f"甲、乙两地的图上距离是多少厘米？\n"
            f"【标准答案】{cm} 厘米\n"
            f"【解析】{km_text} 千米 = {real_cm} 厘米（1 千米 = 100000 厘米）；"
            f"图上距离 = 实际距离 ÷ {den} = {real_cm} ÷ {den} = {cm}（厘米）"
        )
    return (
        f"【题目】在一幅地图上，甲、乙两地的图上距离是 {cm} 厘米，实际距离是 {km_text} 千米。"
        f"这幅地图的比例尺是多少？\n"
        f"【标准答案】1:{den}\n"
        f"【解析】{km_text} 千米 = {real_cm} 厘米；比例尺 = 图上距离 : 实际距离 "
        f"= {cm} : {real_cm} = 1 : {den}"
    )


@_kind("solve_proportion")
def _gen_solve_proportion(sp, rnd, level) -> str:
    """解比例：内项积 = 外项积。

    两种形式分别把 x 放在外项位与内项位——学生只要死套「内项积 = 外项积」
    而不看 x 在哪一侧，就会漏掉一次变形。
    """
    if rnd.random() < 0.5:
        # x : a = b : c → x×c = a×b。取 a = x0×m、c = m×b，则 x = x0 恰为整数。
        x0 = rnd.randint(2, 12)
        m = rnd.randint(2, 9)
        b = rnd.randint(2, 9)
        a, c = x0 * m, m * b
        return (
            f"【题目】解比例 x : {a} = {b} : {c}\n"
            f"【标准答案】x = {x0}\n"
            f"【解析】根据比例的基本性质（内项积 = 外项积）：x × {c} = {a} × {b}，"
            f"{c} × x = {a * b}，x = {a * b} ÷ {c} = {x0}"
        )
    # a : b = x : c → a×c = b×x。取 a = b×k、x0 = k×c，则 x = (b×k)×c÷b = k×c 恰为整数。
    # 注意 x0 必须由 k×c 反推：曾误取 c = x0，真值其实是 k×x0，答案与解析同时错。
    b = rnd.randint(2, 9)
    k = rnd.randint(2, 9)
    c = rnd.randint(2, 9)
    a, x0 = b * k, k * c
    return (
        f"【题目】解比例 {a} : {b} = x : {c}\n"
        f"【标准答案】x = {x0}\n"
        f"【解析】根据比例的基本性质（内项积 = 外项积）：{a} × {c} = {b} × x，"
        f"{a * c} = {b} × x，x = {a * c} ÷ {b} = {x0}"
    )


# ═══════════════════════════════════════════════════════════════════════
# 度量换算
# ═══════════════════════════════════════════════════════════════════════


@_kind("unit_convert")
def _gen_unit_convert(sp, rnd, level) -> str:
    cat, big, small, rate = rnd.choice(_UNIT_RATES)
    k = rnd.choice([1, 2, 3, 4, 5, 6, 8, 12, 15, 25, 35, 45, 60])
    d = rnd.choice([1, 2, 4, 5, 10])
    value = sp.Rational(k, d)
    val = value * rate
    return (
        f"【题目】{_decimal_str(value)} {big} = ( ) {small}\n"
        f"【标准答案】{_decimal_str(val)}\n"
        f"【解析】{cat}单位进率：1 {big} = {rate} {small}，"
        f"故 {_decimal_str(value)} × {rate} = {_decimal_str(val)}（{small}）"
    )


# ═══════════════════════════════════════════════════════════════════════
# kind 全集：分组即来源（PROBLEM_KINDS 由它派生）
# ═══════════════════════════════════════════════════════════════════════
# 顺序 = 注入工具 schema 的顺序，故按「通用 → 六上 → 六下 → 度量」排，
# 让模型先看到通用档、再按册找对应单元的题型。

KIND_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("通用模板", ("linear", "quadratic", "fraction", "percent", "arithmetic")),
    ("六上·分数", ("frac_mul", "frac_div", "frac_mixed", "word_fraction")),
    ("六上·比", ("ratio_simplify", "ratio_share")),
    ("六上·圆", ("circle_circumference", "circle_area", "ring_area")),
    ("六上·百分数", ("percent_change",)),
    ("六下·负数", ("negative_number",)),
    ("六下·百分数（二）", ("discount", "interest", "tax")),
    ("六下·圆柱与圆锥", ("cylinder_surface", "cylinder_volume", "cone_volume")),
    ("六下·比例", ("scale", "solve_proportion")),
    ("度量换算", ("unit_convert",)),
)

# 出题可用的 kind 全集。**唯一来源是上面的 KIND_GROUPS**，不要手写第二份：
# 曾经是手写元组 + 一长串 if 分支两处并存，加题型时极易漏掉一处而不报错。
PROBLEM_KINDS: tuple[str, ...] = tuple(
    kind for _group, kinds in KIND_GROUPS for kind in kinds
)


def kinds_catalog() -> str:
    """按册/单元分组的 kind 清单（工具 schema 与未知 kind 提示共用一份文案）。"""
    return "；".join(f"{group}：{'/'.join(kinds)}" for group, kinds in KIND_GROUPS)
