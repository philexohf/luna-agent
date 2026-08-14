"""数学计算 — sympy 精确运算（治 LLM 心算必错）。

模型不可信任的算术/方程/微积分，一律通过本模块做确定性计算。
"""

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
