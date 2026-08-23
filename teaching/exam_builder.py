"""考试出卷 — 程序化真值组装试卷（教学事务工具箱，v2.18）。

出卷纪律：题目与答案全部来自程序化生成器（math_problem 模板计算 /
code_quiz 模板执行 / chinese 受控题库），LLM 不参与出题与答案判定，杜绝编造。
english 出题机制为 LLM 生成 + 程序化校验（非真值题库），第一波不纳入出卷。
"""

import random
import re
from typing import Any

from luna_agent.teaching.chinese import (
    _CHINESE_KIND_LABEL, _load_chinese_bank, mask_lookalike_question,
)
from luna_agent.teaching.code import _execute_for_answer, code_quiz_handler
from luna_agent.teaching.math import math_problem

MATH_KINDS = ("linear", "quadratic", "fraction", "percent", "arithmetic")
MAX_COUNT = 10


def _norm_count(count: int) -> int:
    try:
        return max(1, min(int(count), MAX_COUNT))
    except (TypeError, ValueError):
        return 5


# ── 数学：模板计算，逐题生成（含答案与解析）────────────────────────────

def _math_questions(kind: str, count: int) -> list[dict[str, str]]:
    kinds = list(MATH_KINDS) if kind in ("", "all") else [kind]
    out: list[dict[str, str]] = []
    for i in range(count):
        k = kinds[i % len(kinds)]
        text = math_problem({"kind": k, "level": "junior"})
        m_statement = re.search(r"【题目】(.*)", text)
        m_answer = re.search(r"【标准答案】(.*)", text)
        m_solution = re.search(r"【解析】(.*)", text)
        if not m_statement:
            continue
        out.append({
            "stem": m_statement.group(1).strip(),
            "answer": m_answer.group(1).strip() if m_answer else "",
            "solution": m_solution.group(1).strip() if m_solution else "",
        })
    return out


# ── 语文：受控题库抽题（不污染教学用 _CHINESE_ASKED 去重状态）────────────

def _chinese_questions(kind: str, count: int) -> list[dict[str, str]]:
    try:
        bank = _load_chinese_bank()
    except (OSError, ValueError, RuntimeError) as e:
        return [{"stem": f"（语文题库加载失败: {e}）", "answer": "", "solution": ""}]
    pool = [it for it in bank["items"] if kind in ("", "all") or it.get("kind") == kind]
    if not pool:
        return [{"stem": "（题库无该题型题目）", "answer": "", "solution": ""}]
    picked = random.sample(pool, min(_norm_count(count), len(pool)))
    out: list[dict[str, str]] = []
    for it in picked:
        label = _CHINESE_KIND_LABEL.get(it["kind"], it["kind"])
        options = it.get("options") or []
        option_lines = "\n".join(f"   {o}" for o in options)
        # v2.26：lookalike 泄底题干挖空（答案字 → （））——题目不再把答案写在题干里
        question = mask_lookalike_question(it["question"], it.get("answer", "")) if it["kind"] == "lookalike" else it["question"]
        out.append({
            "stem": f"[{label}] {question}\n{option_lines}" if option_lines else f"[{label}] {question}",
            "answer": it.get("answer", ""),
            "solution": it.get("explanation", ""),
        })
    return out


# ── 编程：模板执行出题（答案=真实运行输出）─────────────────────────────

def _code_questions(kind: str, count: int) -> list[dict[str, str]]:
    text = code_quiz_handler({"kind": kind or "all", "count": count})
    if text.startswith("参数错误"):
        return [{"stem": text, "answer": "", "solution": ""}]
    blocks = re.findall(r"\[题目 \d+ \| [^\]]+\]\n(.*?)(?=\n\[题目 |\n\[标准答案\]|\Z)", text, re.S)
    answers = {}
    m_ans = re.search(r"\[标准答案\]\s*(.*)", text)
    if m_ans:
        for m in re.finditer(r"第(\d+)题\s*([A-D])", m_ans.group(1)):
            answers[int(m.group(1))] = m.group(2)
    out: list[dict[str, str]] = []
    for i, block in enumerate(blocks, start=1):
        code_m = re.search(r"```python\n(.*?)\n```", block, re.S)
        run_out = _execute_for_answer(code_m.group(1)) if code_m else ""
        letter = answers.get(i, "?")
        out.append({
            "stem": block.strip(),
            "answer": letter,
            "solution": f"程序真实输出：{run_out or '（无输出）'}",
        })
    return out


_SUBJECT_BUILDERS = {
    "math": _math_questions,
    "chinese": _chinese_questions,
    "code": _code_questions,
}


def build_exam(subject: str, count: int = 5, kind: str = "all") -> tuple[str, str]:
    """生成 (试卷 markdown, 答案与解析 markdown)。subject: math/chinese/code。"""
    if subject not in _SUBJECT_BUILDERS:
        return f"参数错误: subject 仅支持 {' / '.join(sorted(_SUBJECT_BUILDERS))}", ""
    if subject == "math" and kind not in ("", "all", *MATH_KINDS):
        return f"参数错误: math 题型仅支持 {' / '.join(['all', *MATH_KINDS])}", ""
    if subject == "chinese" and kind not in ("", "all", "polyphone", "lookalike", "idiom"):
        return "参数错误: chinese 题型仅支持 all / polyphone / lookalike / idiom", ""
    questions = _SUBJECT_BUILDERS[subject](kind, _norm_count(count))
    if not questions:
        return "出题失败（生成器无输出），请重试", ""
    subject_zh = {"math": "数学", "chinese": "语文", "code": "编程"}[subject]
    if any(q["stem"].startswith("（") for q in questions if q["stem"]):
        return "\n\n".join(q["stem"] for q in questions), ""

    title = f"# {subject_zh}试卷"
    lines = [
        title,
        "",
        f"共 {len(questions)} 题｜姓名：＿＿＿＿ 班级：＿＿＿＿ 得分：＿＿＿＿",
        "",
        "---",
        "",
    ]
    ans = ["# 参考答案与解析", ""]
    for i, q in enumerate(questions, start=1):
        stem = q["stem"].replace("\n", "\n")
        lines += [f"**{i}. {stem}**", "", ""]
        ans.append(f"**{i}.** {q['answer'] or '（见解析）'}")
        if q.get("solution"):
            ans.append(f"　解析：{q['solution']}")
        ans.append("")
    exam_md = "\n".join(lines)
    answer_md = "\n".join(ans)
    return exam_md, answer_md
