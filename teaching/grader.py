"""批量批改 — 班级答题卷判题（教学事务工具箱，v2.18/v2.19）。

输入：标准答案文件 + 班级答题卷（每生一份 .md/.txt/.docx）。
解析（统一卷面扫描器，适配真实试卷结构）：
  - 大题标题（二、程序题）区分；无编号题的大题整体为一个判分单元
  - 编号题行（半角 1、/1./1) 等）全局续号
  - 「标准答案：/参考代码：」标记 → 答案区保护（区内不再识别题号行——
    解决答案区分点 1. /（1）与题号同构问题）
  - 题注分值自动提取（（5分）/（总计50分））
判定：
  客观题（choice/judge/blank）程序化真值：归一匹配（全半角/大小写/数值/对错映射）；
  主观题（essay/code）走 LLM 语义判分通道（ai_grading），客观题不受 LLM 影响。
输出：判定明细 + 统计 + 批改报告 .md + 成绩单 .csv（得分制，UTF-8 BOM）。
"""

import csv
import io
import re
from typing import Any

# 大题标题（v2.21 双分支）：
# ① 行首非数字且行内含「N分」（一、简答题（共3小题，总计15分）/ 简答题（15分）/ 综合题。（35分））；
# ② 裸题型词标题（无分值也认）：中文数字+、+题型词（三、简答题 / 二、程序题）——真实卷子存在不带分标题，
#    此前被当散落垃圾丢弃 → section 标签丢失（仅影响 AI 判分 prompt 的大题名显示）。
# 编号题行（1、（5分）…）以数字开头天然排除；答案区分点（一、核心原因 / 二、改进方案）不含题型词不匹配
_MAJOR_RE = re.compile(
    r"^(?!\d)[^\d].*?(\d+(?:\.\d+)?)\s*分"
    r"|^[一二三四五六七八九十]+、\s*(?:简答|填空|选择|判断|程序|综合|应用|论述|计算|问答|分析|设计|操作|上机|阅读|写作)题"
)
# 编号题行：1、A / 1. A / 1) A / 1）A / 1: A / 1．（5分）A / 3.（5分）A
#（点号后须为空白/行尾/括号，避免 2.5 误判）
_ANSWER_LINE_RE = re.compile(r"^(\d+)\s*(?:[、)）:]|[.．](?=\s|$|[（(]))\s*(.*)$")
# 答案区标记：标记后的文本为答案（区内不再识别题号行）
_ANSWER_MARKERS = ("标准答案", "参考代码", "完整标准答案代码")
_SCORE_PAT = re.compile(r"(\d+(?:\.\d+)?)\s*分")
# 无分值大题标题（v2.21）：中文编号+分隔符且以题型词结尾（三、论述题 / （三）综合题）。
# 不含「数字分」；答案区分点（一、核心原因 / 二、改进方案）不以题型词结尾，天然排除
_SECTION_TITLE_RE = re.compile(r"^[（(]?[一二三四五六七八九十]+[）)]?\s*[、.]\s*\S.*?(?:题|问|答题|作文)$")

_VALID_TYPES = ("choice", "judge", "blank", "essay", "code")
_ESSAY_THRESHOLD = 0.6
_ESSAY_HINT = "（主观题为 AI 判分：标准答案对照语义给分，可人工复核）"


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


def _extract_score(text: str) -> int | None:
    """题注分值提取：取最后一个「N分」（（5分）/（共3小题，总计15分）/（总计50分））。"""
    found = _SCORE_PAT.findall(text or "")
    if found:
        try:
            return max(1, int(float(found[-1])))
        except ValueError:
            return None
    return None


def _infer_type(answer: str) -> str:
    """题型启发式推导（标准答案未标注 `|类型` 时）：字母→choice；对错形→judge；
    短文本→blank；长文本→essay。"""
    a = (answer or "").strip()
    if re.fullmatch(r"[a-dA-D]", a):
        return "choice"
    if _judge_norm(a) in ("对", "错"):
        return "judge"
    if len(a) >= 6 and any(ch in a for ch in ",，"):
        return "essay"
    if len(a) > 20:
        return "essay"
    return "blank"


def _scan_units(text: str) -> list[dict[str, Any]]:
    """统一卷面扫描（标准答案/答题卡共用）。

    规则：
    - 大题标题（中文数字+、）开启新 section；无编号题的 section 整体为一个判分单元
    - 编号题行（半角数字+分隔符）→ 新判分单元，全局续号（last_no 递增）
    - 答案区标记（标准答案：/参考代码：/完整标准答案代码：）→ 答案区保护：
      区内行不再识别题号（解决答案区分点 1. /（1）与题号同构），直到下一编号题行或大题标题
    - 题号行无标记时题号行剩余并入答案（兼容手写「1. A」格式）
    返回 [{no, type, score, section, tail, ans(list[str]), raw(list[str])}]
    """
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    lines = [l for l in lines if not (l.startswith("#") or l.startswith("//"))]
    units: list[dict[str, Any]] = []
    last_no = 0
    section = ""
    section_score = 0
    produced_any = False  # 是否已产出过任何单元（首个大题标题前的卷头丢弃）
    pend: dict[str, Any] | None = None
    pend_in_ans = False
    sec_lines: list[str] = []
    sec_ans: list[str] = []
    sec_in_ans = False

    def flush_pend() -> None:
        nonlocal pend, pend_in_ans, produced_any
        if pend is not None and pend["ans"]:
            units.append(pend)
            produced_any = True
        pend = None
        pend_in_ans = False

    def flush_section() -> None:
        nonlocal sec_lines, sec_ans, sec_in_ans, last_no, produced_any, section_score
        if sec_lines:
            # 无大题标题的散落单行（bad line/卷头行）= 垃圾，非大题单元；
            # 有大题标题（程序题/综合题）的单行内容保留（综合题作答可仅一行）
            if len(sec_lines) == 1 and not re.search(r"\d+\s*分", sec_lines[0]) and not section:
                sec_lines = []
                sec_ans = []
                sec_in_ans = False
                section_score = 0
                return
            last_no += 1
            qtype = "code" if "程序" in section else "essay"
            score = section_score or _extract_score("".join(sec_lines)) or 1
            units.append({
                "no": last_no, "type": qtype, "score": score, "section": section,
                "tail": "", "ans": list(sec_ans or sec_lines), "raw": list(sec_lines),
            })
            produced_any = True
        sec_lines = []
        sec_ans = []
        sec_in_ans = False
        section_score = 0

    for line in lines:
        m = _MAJOR_RE.match(line)
        if m:
            # 大题标题（含「N分」）无视答案区保护：答案区分点（一、核心原因/1. 数据预处理）
            # 不含「数字分」天然不匹配，保护只对它们生效
            # 首个大题标题前的未决内容 = 卷头（页眉/考试信息），丢弃
            if not produced_any and pend is None:
                sec_lines = []
                sec_ans = []
            flush_pend()
            flush_section()
            section = re.split(r"[（(．.。]\s*\d", line, maxsplit=1)[0].strip() or "大题"
            section_score = _extract_score(line) or 0
            continue
        # 无分值大题标题（三、论述题 / （三）论述题）：题干区识别为新 section
        # （v2.21：分值未写在标题行的卷面不再丢 section）。答案区分点（一、核心原因）
        # 在答案区保护内（pend_in_ans/sec_in_ans）或题号行剩余（pend 内），天然不进入此分支
        if not pend_in_ans and not sec_in_ans and _SECTION_TITLE_RE.match(line):
            flush_pend()
            flush_section()
            section = line.strip()
            section_score = 0
            continue
        # 旧格式兼容：1|choice|A（显式非法类型丢弃）
        if "|" in line:
            parts = [p.strip() for p in re.split(r"[|｜]", line)]
            if re.match(r"^\d+$", parts[0]) and len(parts) >= 2:
                flush_pend()
                if parts[1].lower() not in _VALID_TYPES:
                    continue
                qtype = parts[1].lower()
                rest = parts[2:]
                score = 1
                sc = [r for r in rest if r.startswith("score:")]
                if sc:
                    try:
                        score = max(1, int(float(sc[0][6:])))
                    except ValueError:
                        pass
                answers = [r for r in rest if r.strip() and not r.startswith("score:")]
                if answers:
                    last_no += 1
                    units.append({"no": last_no, "type": qtype, "score": score, "section": section,
                                  "tail": "", "ans": answers, "raw": [line]})
                continue
        m = _ANSWER_LINE_RE.match(line)
        # 真题号行判定：行内含「N分」（如 2、（5分））或行内类型标注（1. A | choice）→ 无条件切
        # 新题（即使答案区保护中——真题号行总是切断答案区）；
        # 或行短（答题卡「1、」空题号行）且不在答案区保护中
        is_question = bool(re.search(r"\d+\s*分", line)) or "|" in line or (
            len(line) <= 20 and not (pend_in_ans or sec_in_ans)
        )
        if m and is_question:
            flush_pend()
            last_no += 1
            tail = m.group(2).strip()
            qtype = ""
            score = 1
            if "|" in tail:
                # 行内标注：1. A | choice | score:2
                seg = [s.strip() for s in tail.split("|")]
                sc = [s for s in seg if s.startswith("score:")]
                if sc:
                    try:
                        score = max(1, int(float(sc[0][6:])))
                    except ValueError:
                        pass
                seg = [s for s in seg if s.strip() and not s.startswith("score:")]
                if seg and seg[-1].lower() in _VALID_TYPES:
                    qtype = seg[-1].lower()
                    seg = seg[:-1]
                tail = "|".join(seg).strip()
            pend = {
                "no": last_no, "type": qtype,
                "score": score if score > 1 else (_extract_score(tail) or 1),
                "section": section, "tail": tail, "ans": [tail] if tail else [],
                "raw": [line],
            }
            continue
        if pend is not None:
            if any(line.startswith(k) for k in _ANSWER_MARKERS):
                if pend["ans"] == [pend["tail"]] and pend["tail"]:
                    pend["ans"] = []  # 题干行丢弃，答案从标记后开始
                # 同行答案（「标准答案：A」）：冒号后内容直接提取，否则单元会整题丢失
                rest = re.split(r"[:：]", line, maxsplit=1)
                if len(rest) == 2 and rest[1].strip():
                    pend["ans"].append(rest[1].strip())
                pend_in_ans = True
                continue
            # 答案区已有内容后的中文编号题型词行 = 新大题标题（v2.21：无分值标题切断答案区；
            # 答案区分点（二、改进方案）不以题型词结尾，天然不匹配）
            if pend_in_ans and pend["ans"] and _SECTION_TITLE_RE.match(line):
                flush_pend()
                flush_section()
                section = line.strip()
                section_score = 0
                continue
            pend["ans"].append(line)
            pend["raw"].append(line)
        else:
            if any(line.startswith(k) for k in _ANSWER_MARKERS):
                if not sec_in_ans:
                    sec_ans = []
                rest = re.split(r"[:：]", line, maxsplit=1)
                if len(rest) == 2 and rest[1].strip():
                    sec_ans.append(rest[1].strip())
                sec_in_ans = True
                continue
            # 答案区已有内容后的中文编号题型词行 = 新大题标题（同 pend 分支：切断答案区）
            if sec_in_ans and sec_ans and _SECTION_TITLE_RE.match(line):
                flush_pend()
                flush_section()
                section = line.strip()
                section_score = 0
                continue
            sec_lines.append(line)
            if sec_in_ans:
                sec_ans.append(line)
    flush_pend()
    flush_section()
    _ESSAY_SECTIONS = ("简答", "问答", "论述", "分析", "综合", "应用", "阅读")
    for u in units:
        if not u.get("type"):
            # 推导用答案全文（首行可能只是短句，全文长度才能识别长文本主观题）
            t = _infer_type("\n".join(u["ans"]))
            # 大题名兜底：简答/问答等大题下短答案（无逗号/长度不足）也归 essay（v2.21）
            if t == "blank" and u.get("section") and any(k in u["section"] for k in _ESSAY_SECTIONS):
                t = "essay"
            u["type"] = t
    return units


def parse_standard(text: str) -> list[dict[str, Any]]:
    """标准答案解析 → [{no, type, answers(list[str]), score}]（签名不变）。"""
    items: list[dict[str, Any]] = []
    for u in _scan_units(text):
        if not u["ans"]:
            continue
        items.append({"no": u["no"], "type": u["type"], "answers": u["ans"], "score": u["score"]})
    items.sort(key=lambda x: x["no"])
    return items


def parse_answer_sheet(text: str) -> dict[int, str]:
    """答题卷解析（签名不变）：{全局题号: 作答文本}。"""
    answers: dict[int, str] = {}
    for u in _scan_units(text):
        content = "\n".join(u["ans"] or u["raw"]).strip()
        if content:
            answers[u["no"]] = content
    return answers


def grade_one(qtype: str, student_answer: str, standard: list[str]) -> bool:
    """单题客观判定：True=对 False=错（含未答——未答视为错）。"""
    if not student_answer or not student_answer.strip():
        return False
    if qtype == "choice":
        sa = normalize_answer(student_answer)
        return any(normalize_answer(a) == sa for a in standard)
    if qtype == "judge":
        sa = _judge_norm(student_answer)
        return any(_judge_norm(a) == sa for a in standard)
    if qtype == "blank":
        # 语义约定：`/` = 该题多可接受答案（任一命中即对）；`;` = 多空（逐空归一匹配）。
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
        # 短文本关键词弱判（长文本主观题走 LLM 判分通道，不在此判定）
        keywords = _split_keywords(standard[0] if standard else "")
        if not keywords:
            return False
        sa = normalize_answer(student_answer)
        hit = sum(1 for k in keywords if normalize_answer(k) in sa)
        return hit / len(keywords) >= _ESSAY_THRESHOLD
    return False


def grade_sheets(standard: list[dict[str, Any]], sheets: list[dict[str, Any]]) -> dict[str, Any]:
    """客观题批量判定（签名不变）：sheets=[{name, answers:{no:text}}] → rows + stats。"""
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
    max_score = max((r["max"] for r in rows), default=1)
    stats = {
        "n": n,
        "avg_score": round(total_score / n, 1) if n else 0,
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
    """成绩单 CSV（得分制，UTF-8 BOM）。

    result 兼容两种形态：grade_sheets 输出（answers 为 bool）或
    server 端点合并后的得分矩阵（cells: {no: {score, max}}）。
    """
    nos = [it["no"] for it in standard]
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["学生名"] + [f"题{no}" for no in nos] + ["总分", "正确率"])
    rows = result["rows"] if "rows" in result else result.get("score_rows", [])
    for row in rows:
        cells = []
        for no in nos:
            v = row["answers"].get(no)
            if isinstance(v, dict):
                cells.append(str(v.get("score", 0)))
            else:
                cells.append("1" if v else "0")
        rate = f"{round(row['score'] / row['max'] * 100, 1)}%" if row["max"] else "0%"
        writer.writerow([_csv_safe_name(row["name"])] + cells + [str(row["score"]), rate])
    return "\ufeff" + buf.getvalue()


def build_grade_report(standard: list[dict[str, Any]], result: dict[str, Any]) -> str:
    """批改汇总 .md：明细表 + 统计 + 高频错题 + 主观题理由（AI 判分标注）。"""
    stats = result["stats"]
    nos = [it["no"] for it in standard]
    rows = result["rows"] if "rows" in result else result.get("score_rows", [])
    subjective = {it["no"] for it in standard if it["type"] in ("essay", "code")}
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
    for row in rows:
        cells = []
        for no in nos:
            v = row["answers"].get(no)
            if isinstance(v, dict):
                if v.get("graded") is False:
                    cells.append("⏳")
                else:
                    cells.append(str(v.get("score", 0)))
            else:
                cells.append("✅" if v else "❌")
        rate = f"{round(row['score'] / row['max'] * 100, 1)}%" if row["max"] else "0%"
        lines.append(f"| {row['name']} | " + " | ".join(cells) + f" | {row['score']} | {rate} |")
    lines += ["", "## 高频错题（客观题）", ""]
    if stats.get("top_wrong"):
        for item in stats["top_wrong"]:
            std = next((it for it in standard if it["no"] == item["no"]), None)
            ans = " / ".join(std["answers"]) if std else ""
            lines.append(
                f"- **题{item['no']}**（{item['type']}，{item['wrong']} 人答错）：标准答案「{ans}」"
            )
    else:
        lines.append("无（无人答错）。")
    if subjective:
        lines += ["", "## 主观题评分理由（AI 判分，可人工复核）", ""]
        for row in rows:
            reasons = []
            for no in nos:
                if no not in subjective:
                    continue
                v = row["answers"].get(no)
                if isinstance(v, dict):
                    tag = "⏳ 待人工" if v.get("graded") is False else f"{v.get('score', 0)} 分"
                    why = v.get("reason", "")
                    reasons.append(f"题{no}：{tag}" + (f"（{why}）" if why else ""))
            if reasons:
                lines.append(f"- **{row['name']}**：" + "；".join(reasons))
        lines.append("")
        lines.append("> 主观题（简答/程序）为 AI 语义判分：与标准答案对比要点给分，可人工复核调整。")
    return "\n".join(lines)
