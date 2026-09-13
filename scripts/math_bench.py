"""math-bench 评测回归：直接调用 math_calc 处理并比对标准答案。

用法:
  python scripts/math_bench.py            # 跑全部
  python scripts/math_bench.py --fast     # 只跑方程类
退出码 0 = 全过，非 0 = 有失败。
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.math import math_calc  # noqa: E402


def norm(s: str) -> str:
    """归一化：去空白、全角转半角、去括号、统一乘号。"""
    s = s.replace("−", "-").replace("×", "*").replace("÷", "/")
    s = s.replace("（", "(").replace("）", ")").replace(" ", "")
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fast", action="store_true")
    args = ap.parse_args()

    bench = json.loads((Path(__file__).resolve().parent.parent / "math-bench.json").read_text(encoding="utf-8"))
    fail = 0
    total = 0
    for name, case in bench.items():
        if args.fast and case.get("kind") not in ("linear", "quadratic"):
            continue
        total += 1
        out = math_calc(case)
        if out.startswith("[math-error]"):
            print(f"FAIL {name}: error -> {out}")
            fail += 1
            continue
        body = _extract_answer(out, case)
        expected = case["expected"]
        # forbid: 输出里不得出现的子串（如浮点毛刺 "000000"）。
        # 数值等价不足以保证答案形态正确——`30.0000000000000` 也等价于 30，
        # 但它会被模型照抄，故单独锁一道。
        banned = [b for b in case.get("forbid", []) if b in out]
        if banned:
            print(f"FAIL {name}: 输出含禁用子串 {banned} -> {out}")
            fail += 1
            continue
        # 用 sympy 归一化比较（容表达式不同写法）
        ok = _sympy_equal(body, expected)
        print(("OK   " if ok else "FAIL ") + f"{name}: {body}  (期望 {expected})")
        if not ok:
            fail += 1
    print(f"\n{total - fail}/{total} 通过")
    return 1 if fail else 0


def _extract_answer(out: str, case: dict) -> str:
    """从工具输出中提取答案片段：solve 取『 的解: 』后，其余取『 = 』后。"""
    body = out.split("]", 1)[-1].strip() if out.startswith("[math]") else out
    if " 的解: " in body:
        return body.split(" 的解: ", 1)[-1]
    if " = " in body:
        return body.split(" = ", 1)[-1]
    return body


def _sympy_equal(actual: str, expected: str) -> bool:
    import sympy as sp
    try:
        a = sp.sympify(actual)
    except Exception:
        # 非表达式结果（如含文字的解析），退回文本比对
        return norm(actual) == norm(expected)
    try:
        e = sp.sympify(expected)
    except Exception:
        return norm(actual) == norm(expected)
    try:
        return sp.simplify(a - e) == 0
    except Exception:
        return norm(actual) == norm(expected)


if __name__ == "__main__":
    raise SystemExit(main())
