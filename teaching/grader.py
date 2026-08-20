"""批量批改 — 班级答题卷程序化判题（教学事务工具箱，v2.18）。

输入：标准答案文件（与答题卷同款 md 格式：题号行+答案，答案后可 `|类型` 标注，
     未标注时按答案启发式推导题型）+ 班级答题卷文件夹（每生一份 .md）。
判定（程序化真值，不引入 LLM 不确定性）：
  choice 字母归一匹配；judge 对错归一（√/×、对/错、T/F、1/0）；
  blank 归一化（trim/大小写/全半角/数值格式）+ 多可接受答案（/ 分隔）+ 多空（; 分隔）；
  essay 关键词弱判（标准答案给关键词，覆盖率 ≥ 阈值，诚实标注）。
输出：判定明细 + 统计（正确率/高频错题）+ 批改报告 .md + 成绩单 .csv（UTF-8 BOM）。
"""

import csv
import io
import re
from typing import Any

# 答题卷题号行：`1. A` / `1、A` / `1) A` / `1）A` / `1: A`（点号后要求空白，避免 2.5 误判）
_ANSWER_LINE_RE = re.compile(r"^(\d+)\s*(?:[、)）:]|\.\s+)\s*(.*)$")
_ESSAY_THRESHOLD = 0.6

_VALID_TYPES = ("choice", "judge", "blank", "essay")
_ESSAY_HINT = "（问答题为关键词判分：标准答案请用逗号分隔关键词，如「光合作用,叶绿体,二氧化碳」）"


def _to_halfwidth(text: str) -> str:
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if code == 0x3000:
            out.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def normalize_answer(text: str) -> str:
    """答案归一化：全半角统一 + 小写 + trim + 数值格式统一（1.0=1）。"""
    t = _to_halfwidth(text).strip().lower()
    try:
        f = float(t)
        if t.count(".") == 1:
            return str(int(f)) if f == int(f) else repr(f)
    except ValueError:
        pass
    return t


def _judge_norm(text: str) -> str:
    t = normalize_answer(text)
    if t in ("对", "√", "t", "true", "1", "正确", "yes", "y"):
        return "对"
    if t in ("错", "×", "x", "f", "false", "0", "错误", "no", "n"):
        return "错"
    return t


def _split_keywords(text: str) -> list[str]:
    return [k.strip() for k in re.split(r"[,，]", text) if k.strip()]


def _infer_type(answer: str) -> str:
    """题型启发式推导（标准答案未标注 `|类型` 时）：字母→choice；对错形→judge；
    含逗号关键词且较长→essay；其余→blank。"""
    a = answer.strip()
    if re.fullmatch(r"[a-dA-D]", a):
        return "choice"
    if _judge_norm(a) in ("对", "错"):
        return "judge"
    if len(a) >= 6 and any(ch in a for ch in ",，"):
        return "essay"
    return "blank"


def parse_standard(text: str) -> list[dict[str, Any]]:
    """标准答案表解析（答题卷同款 md 格式）。

    新格式（答题卷同款）：「题号. 答案 [|类型] [|score:分值]」——类型缺省按答案推导；
    旧格式兼容：「题号|类型|答案[|可接受答案…]」（显式非法类型行丢弃）。
    无效行忽略；空表返回 []。
    """
    items: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        parts = [p.strip() for p in re.split(r"[|｜]", line)]
        m = re.match(r"^(\d+)\s*[.、)）:]?\s*(.*)$", parts[0])
        if not m:
            continue
        no = int(m.group(1))
        inline = m.group(2).strip()  # 新格式行内答案（空 = 旧格式）
        rest = parts[1:]
        score = 1
        scored = [r for r in rest if r.startswith("score:")]
        if scored:
            try:
                score = max(1, int(float(scored[0][6:])))
            except ValueError:
                score = 1
        rest = [r for r in rest if not r.startswith("score:")]
        if not inline:
            # 旧格式：题号|类型|答案 —— 显式非法类型丢弃（不进入推导）
            if rest and rest[0].lower() not in _VALID_TYPES:
                continue
        qtype = rest[0].lower() if rest and rest[0].lower() in _VALID_TYPES else ""
        if qtype:
            rest = rest[1:]
        answers = ([inline] if inline else []) + [r for r in rest if r.strip()]
        if not answers:
            continue
        if not qtype:
            qtype = _infer_type(answers[0])
        items.append({"no": no, "type": qtype, "answers": answers, "score": score})
    items.sort(key=lambda x: x["no"])
    return items


def parse_answer_sheet(text: str) -> dict[int, str]:
    """答题卷 md 解析：按题号行切分，答案取题号行后至下一题号行前（支持多行问答题）。"""
    answers: dict[int, str] = {}
    cur_no: int | None = None
    buf: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        m = _ANSWER_LINE_RE.match(line)
        if m:
            no = int(m.group(1))
            if cur_no is not None and buf:
                answers[cur_no] = "\n".join(buf).strip()
            cur_no = no
            buf = [m.group(2).strip()]
        elif cur_no is not None and line:
            buf.append(line)
    if cur_no is not None and buf:
        answers[cur_no] = "\n".join(buf).strip()
    return answers


def grade_one(qtype: str, student_answer: str, standard: list[str]) -> bool:
    """单题判定：True=对 False=错（含未答——未答视为错）。"""
    if not student_answer or not student_answer.strip():
        return False
    if qtype == "choice":
        sa = normalize_answer(student_answer)
        return any(normalize_answer(a) == sa for a in standard)
    if qtype == "judge":
        sa = _judge_norm(student_answer)
        return any(_judge_norm(a) == sa for a in standard)
    if qtype == "blank":
        # 语义约定：`/` = 该题多可接受答案（任一命中即对）；`;` = 多空（逐空归一匹配，全对才判对）。
        # 标准答案含分号 → 多空：按空序号位置匹配；不含分号 → 单空多可接受。
        has_multi_blanks = any(";" in a for a in standard)
        if has_multi_blanks:
            std_blanks = [s for a in standard for s in a.split(";") if s.strip()]
            s_blanks = [b.strip() for b in student_answer.split(";") if b.strip()]
            if len(s_blanks) != len(std_blanks):
                return False
            return all(normalize_answer(sb) == normalize_answer(sa) for sb, sa in zip(s_blanks, std_blanks))
        sa = normalize_answer(student_answer)
        accepted = []
        for a in standard:
            accepted.extend(s.strip() for s in a.split("/") if s.strip())
        return any(normalize_answer(a) == sa for a in accepted)
    if qtype == "essay":
        # 关键词弱判：标准答案首项按逗号分割为关键词；覆盖率达标判对
        keywords = _split_keywords(standard[0])
        if not keywords:
            return False
        sa = normalize_answer(student_answer)
        hit = sum(1 for k in keywords if normalize_answer(k) in sa)
        return hit / len(keywords) >= _ESSAY_THRESHOLD
    return False


def grade_sheets(standard: list[dict[str, Any]], sheets: list[dict[str, Any]]) -> dict[str, Any]:
    """批量判定：sheets=[{name, answers:{no:text}}] → 判定矩阵 + 统计。"""
    qmap = {it["no"]: it for it in standard}
    rows: list[dict[str, Any]] = []
    for sheet in sheets:
        row: dict[str, Any] = {"name": sheet["name"], "answers": {}, "score": 0, "max": 0}
        for no, it in qmap.items():
            sa = sheet["answers"].get(no, "")
            ok = grade_one(it["type"], sa, it["answers"])
            row["answers"][no] = ok
            row["max"] += it["score"]
            if ok:
                row["score"] += it["score"]
        rows.append(row)
    rows.sort(key=lambda r: -r["score"])
    n = len(rows)
    wrong_counts: dict[int, int] = {}
    for no in qmap:
        wrong_counts[no] = sum(1 for r in rows if not r["answers"][no])
    top_wrong = sorted(wrong_counts.items(), key=lambda kv: -kv[1])[:5]
    total_score = sum(r["score"] for r in rows)
    avg_score = round(total_score / n, 1) if n else 0
    max_score = max((r["max"] for r in rows), default=1)
    stats = {
        "n": n,
        "avg_score": avg_score,
        "max_score": max_score,
        "full_marks": sum(1 for r in rows if r["max"] and r["score"] == r["max"]),
        "pass_rate": round(sum(1 for r in rows if r["score"] >= max_score * 0.6) / n * 100, 1) if n else 0,
        "top_wrong": [{"no": no, "wrong": cnt, "type": qmap[no]["type"]} for no, cnt in top_wrong if cnt > 0],
    }
    return {"rows": rows, "stats": stats, "qmap": {str(no): it["type"] for no, it in qmap.items()}}


def _csv_safe_name(name: str) -> str:
    """CSV 公式注入防护（OWASP）：单元格以 =+-@ 开头时前缀单引号，Excel 不执行公式。"""
    if name.startswith(("=", "+", "-", "@")):
        return "'" + name
    return name


def build_scores_csv(standard: list[dict[str, Any]], result: dict[str, Any]) -> str:
    """成绩单 CSV（UTF-8 BOM，Excel 直接打开）：学生名 + 每题得分 + 总分 + 正确率。"""
    nos = [it["no"] for it in standard]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["学生名"] + [f"题{no}" for no in nos] + ["总分", "正确率"])
    for row in result["rows"]:
        cells = ["1" if row["answers"][no] else "0" for no in nos]
        rate = f"{round(row['score'] / row['max'] * 100, 1)}%" if row["max"] else "0%"
        writer.writerow([_csv_safe_name(row["name"])] + cells + [str(row["score"]), rate])
    return "\ufeff" + buf.getvalue()


def build_grade_report(standard: list[dict[str, Any]], result: dict[str, Any], answer_text: str = "") -> str:
    """批改汇总 .md：明细表 + 统计 + 高频错题。"""
    stats = result["stats"]
    nos = [it["no"] for it in standard]
    lines = [
        "# 班级批改汇总",
        "",
        f"共 {stats['n']} 人｜平均分 {stats['avg_score']}/{stats['max_score']}｜"
        f"满分 {stats['full_marks']} 人｜及格率 {stats['pass_rate']}%",
        "",
        "## 成绩明细",
        "",
        "| 学生 | " + " | ".join(f"题{no}" for no in nos) + " | 总分 | 正确率 |",
        "|------|" + "|".join("---" for _ in nos) + "|------|--------|",
    ]
    for row in result["rows"]:
        cells = ["✅" if row["answers"][no] else "❌" for no in nos]
        rate = f"{round(row['score'] / row['max'] * 100, 1)}%" if row["max"] else "0%"
        lines.append(f"| {row['name']} | " + " | ".join(cells) + f" | {row['score']} | {rate} |")
    lines += ["", "## 高频错题", ""]
    if stats["top_wrong"]:
        for item in stats["top_wrong"]:
            std = next((it for it in standard if it["no"] == item["no"]), None)
            ans = " / ".join(std["answers"]) if std else ""
            lines.append(
                f"- **题{item['no']}**（{item['type']}，{item['wrong']} 人答错）：标准答案「{ans}」"
            )
    else:
        lines.append("无（无人答错）。")
    if any(it["type"] == "essay" for it in standard):
        lines.append("")
        lines.append("> 问答题为关键词判分（标准答案关键词覆盖率 ≥ 60% 判对）。")
    return "\n".join(lines)
