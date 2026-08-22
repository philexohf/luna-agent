"""模板驱动出卷（教学事务工具箱，v2.26）。

工作流：docx 试卷模板（完整样例卷 或 只有题型标题的空模板）+ 教学资料
（教程/题库等）→ LLM 依据资料按模板结构出题 → 以模板为基底写出 docx 试卷
（保留版式/字体/题注）＋ 独立答案 docx。

纪律：题目内容由 LLM 依据资料生成（资料约束防编造），题号/分值/版式由
程序化逻辑保证（总分恒为 100，题注（N分）程序写入）。
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

from luna_agent.teaching.grader import _to_halfwidth

# 分节标题 → 题型（复用 grader 的分节识别，方向相反：grader 解析答题卷、本模块解析模板）
_SECTION_TYPE_HINTS = {
    "选择": "choice", "判断": "judge", "正误": "judge", "填空": "blank",
    "解答": "essay", "问答": "essay", "计算": "essay", "论述": "essay",
    "简答": "essay", "综合": "essay", "作文": "essay", "编程": "code", "代码": "code",
}

# 模板分节标题：可选中文序号前缀 + 题型词 + 可选分值注（整行为节标题）。
# 兼容真实模板三种写法：「一、选择题（每题3分）」「简答题（35分）」「综合题。（35分）」
_SECTION_WORDS = (
    "选择题", "判断题", "填空题", "简答题", "解答题", "应用题", "计算题",
    "论述题", "综合题", "程序题", "问答题", "写作题", "作文", "阅读理解", "完形填空",
)
_TEMPLATE_SECTION_RE = re.compile(
    r"^(?:[（(]?[一二三四五六七八九十]+[）)]?\s*[、.]\s*)?(?:"
    + "|".join(re.escape(w) for w in _SECTION_WORDS)
    + r")(?:\s*[。.、]?\s*[（(][^）)]*[）)])?\s*$"
)
_TEMPLATE_SECTION_MAX_LEN = 30

# 题号段：1. / 1、 / 1．/ 裸「1．」（题号行可无内容——真实模板如此）
_QNUM_RE = re.compile(r"^\s*\d+\s*[.、．]\s*")
# 答案区起始（独立答案 docx，模板自带答案区应删除）
_ANSWER_HEAD_RE = re.compile(r"^\s*(参考答案|答案[:：]|附[:：]?答案)", re.I)
# 分值注：每题N分 / 共N分 / 总计N分 / 裸括号分值（简答题(35分)——排除「每题」）
_SCORE_PER_RE = re.compile(r"每题\s*([0-9.]+)\s*分")
_SCORE_TOTAL_RE = re.compile(
    r"(?:共|总计)\s*([0-9.]+)\s*分|\((?![^()]*每题)([0-9.]+)\s*分\)"
)

# LLM 输出材料截断预算
_MAX_MATERIAL_PER_FILE = 12_000
_MAX_MATERIAL_TOTAL = 60_000


def _infer_section_type(title: str) -> str:
    for kw, t in _SECTION_TYPE_HINTS.items():
        if kw in title:
            return t
    return "essay"


# ─────────────────────────── 模板解析 ───────────────────────────


class SectionSpec:
    """一个题型分节：标题段 + 该节全部段落（含示例题区）+ 分值注。"""

    __slots__ = ("title", "type", "score_per", "score_total", "header_para", "body_paras")

    def __init__(self, title: str, header_para: Paragraph):
        self.title = title
        self.type = _infer_section_type(title)
        self.score_per: int | None = None   # 每题分值（「每题3分」）
        self.score_total: int | None = None  # 节总分（「共18分」）
        m = _SCORE_PER_RE.search(title)
        if m:
            try:
                self.score_per = max(1, round(float(m.group(1))))
            except ValueError:
                pass
        m = _SCORE_TOTAL_RE.search(title)
        if m:
            try:
                val = m.group(1) or m.group(2)
                self.score_total = max(1, round(float(val)))
            except ValueError:
                pass
        self.header_para = header_para
        self.body_paras: list[Paragraph] = []

    def sample_count(self) -> int:
        """该节示例题数量（题号段计数；空模板为 0）。"""
        return sum(1 for p in self.body_paras if _QNUM_RE.match(_to_halfwidth(p.text.strip())))

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title, "type": self.type, "sample_count": self.sample_count(),
            "score_per": self.score_per, "score_total": self.score_total,
        }


class TemplateSpec:
    """模板结构：持有打开的 Document（写出时复用同一份内存文档）。"""

    def __init__(self, doc: Document, title: str, header_paras: list[Paragraph],
                 sections: list[SectionSpec], tail_paras: list[Paragraph]):
        self.doc = doc
        self.title = title
        self.header_paras = header_paras  # 卷头段落（保留）
        self.sections = sections
        self.tail_paras = tail_paras      # 卷尾段落（答案区，写卷时删除）

    @property
    def mode(self) -> str:
        """sample=完整样例卷（含示例题）；blank=只有题型标题的空模板。"""
        return "sample" if any(s.sample_count() > 0 for s in self.sections) else "blank"

    def to_preview(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "mode": self.mode,
            "sections": [s.to_dict() for s in self.sections],
            "question_count": sum(s.sample_count() for s in self.sections),
        }


def load_spec(docx_path: str | Path) -> TemplateSpec:
    """打开模板并解析结构（样例卷与空模板统一处理：分节标题切分节，题号段=示例题）。"""
    doc = Document(str(docx_path))
    paras = doc.paragraphs  # 顺序遍历；表格内内容保留不动（模板基底天然携带）
    sections: list[SectionSpec] = []
    header: list[Paragraph] = []
    tail: list[Paragraph] = []
    cur: SectionSpec | None = None
    in_answer = False
    title = ""
    for p in paras:
        text = _to_halfwidth(p.text.strip())
        if in_answer:
            tail.append(p)
            continue
        if _ANSWER_HEAD_RE.match(text):
            in_answer = True
            tail.append(p)
            continue
        if _TEMPLATE_SECTION_RE.match(text) and len(text) <= _TEMPLATE_SECTION_MAX_LEN:
            cur = SectionSpec(text, p)
            sections.append(cur)
            continue
        if cur is None:
            header.append(p)
            if not title and text:
                title = text
        else:
            cur.body_paras.append(p)
    if not title:
        title = Path(docx_path).stem
    return TemplateSpec(doc, title, header, sections, tail)


# ─────────────────────────── LLM 出题 ───────────────────────────

_EXAM_PROMPT = """你是严谨的试卷命题专家。请根据【试卷结构】与【教学资料】，按结构生成试卷题目。

【试卷结构】（分节标题必须与模板一一对应、顺序一致）：
{structure}

【教学资料】：
{materials}

要求：
1. 题目必须出自资料内容（知识点/概念/例题/练习），严禁编造资料之外的考点。
2. 每节 score_total 为该节总分（有分值注的按注值，未注的由你按题型惯例拟定），所有节分数之和必须严格等于 100。
3. 题量由你按分值合理分配（选择/判断/填空每题约 2-3 分；解答/计算/论述题每题 8-12 分），每节至少 1 题；模板注明「每题N分」时，该节每题按 N 分、题量凑满该节总分。
4. 仅输出一个 JSON 对象（不要代码块标记、不要注释、不要多余文字），格式：
{{"sections":[{{"title":"一、选择题","score_total":20,"questions":[{{"stem":"题干","options":["A. ...","B. ...","C. ...","D. ..."],"answer":"A","explanation":"解析"}}]}}]}}
5. 字段约定：
   - options 仅选择题需要（至少 2 项，首字母 A. B. C. D. 标注）；判断题无需 options，answer 填「对/错」；
   - 填空题题干用 ____（4 个下划线）表示空格；解答题 answer 给答题要点、explanation 给完整解析；
   - stem 必须为纯题干文本（不要自带题号与分值，程序会统一标注）。"""


def _structure_text(spec: TemplateSpec) -> str:
    lines = []
    for s in spec.sections:
        note = f"（{s.type}"
        if s.score_per:
            note += f"，每题 {s.score_per} 分"
        if s.score_total:
            note += f"，共 {s.score_total} 分"
        note += "）" if len(note) > len(f"（{s.type}") else ""
        lines.append(f"{s.title}{note}")
    return "\n".join(lines)


def _extract_json(text: str) -> dict[str, Any] | None:
    """LLM 输出容错：剥首尾完整代码块包裹 → 括号配对提取 → json.loads。

    注意：只剥「开头 ```json / 结尾 ```」的完整包裹；answer 内嵌的 ```python 代码块
    在 JSON 字符串内，由括号配对的 in_str 状态天然跳过，不能整体剥除（会截断 JSON）。
    """
    text = (text or "").strip()
    m = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    if m:
        text = m.group(1).strip()
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except json.JSONDecodeError:
                    return None
    return None


_SEQ_PREFIX_RE = re.compile(r"^[（(]?[一二三四五六七八九十]+[）)]?\s*[、.]\s*")


def _norm_section_title(title: str) -> tuple[str, str]:
    """(压缩空白原样, 去序号核心)——AI 可能省略/添加序号与分值注，核心部分匹配即可。"""
    t = re.sub(r"\s+", "", _to_halfwidth(title))
    core = _SEQ_PREFIX_RE.sub("", t)
    return t, core


def _validate_sections(data: dict[str, Any], spec: TemplateSpec) -> tuple[bool, str]:
    """LLM 输出结构校验：分节与模板一一对应、字段齐备。

    标题匹配容忍 AI 省略/添加序号与分值注（「二、程序题」↔「二、 程序题(50分)」），
    写卷时分节标题以模板为权威，AI 标题仅用于对齐节序。
    """
    sections = data.get("sections")
    if not isinstance(sections, list) or not sections:
        return False, "AI 输出缺少 sections"
    if len(sections) != len(spec.sections):
        return False, f"分节数量不匹配（模板 {len(spec.sections)} 节，AI 输出 {len(sections)} 节）"
    for out_sec, tpl_sec in zip(sections, spec.sections):
        ai_raw, ai_core = _norm_section_title(str(out_sec.get("title", "")))
        tpl_raw, tpl_core = _norm_section_title(tpl_sec.title)
        if not (ai_raw == tpl_raw or tpl_raw.startswith(ai_raw)
                or tpl_core.startswith(ai_core) or ai_core.startswith(tpl_core)):
            return False, f"分节标题不一致（期望「{tpl_sec.title}」，AI 输出「{out_sec.get('title')}」）"
        try:
            score_total = int(out_sec.get("score_total", 0))
        except (TypeError, ValueError):
            return False, f"「{tpl_sec.title}」分值不是数字"
        if score_total < 1:
            return False, f"「{tpl_sec.title}」分值须 ≥1"
        questions = out_sec.get("questions")
        if not isinstance(questions, list) or not questions:
            return False, f"「{tpl_sec.title}」没有题目"
        for q in questions:
            if not isinstance(q, dict) or not str(q.get("stem", "")).strip():
                return False, f"「{tpl_sec.title}」存在空题干"
            if not str(q.get("answer", "")).strip():
                return False, f"「{tpl_sec.title}」存在缺答案的题"
            if tpl_sec.type == "choice" and len(q.get("options") or []) < 2:
                return False, f"「{tpl_sec.title}」选择题选项不足"
    return True, ""


def _normalize_scores(data: dict[str, Any], spec: "TemplateSpec | None" = None) -> None:
    """100 分约束。

    - 模板各节注有分值（「共N分」）→ 以模板分值为基准：合计正好 100 时原样保留；
      合计 ≠100 时按比例缩放至 100（round + 尾差修正到最后一节）。
    - 空模板/部分注值 → 按 AI 输出比例缩放至总和 100。
    """
    sections = data["sections"]
    if spec is not None and all(s.score_total for s in spec.sections):
        for sec_data, sec_spec in zip(sections, spec.sections):
            sec_data["score_total"] = sec_spec.score_total
    total = sum(int(s["score_total"]) for s in sections)
    if total == 100:
        return
    scale = 100.0 / total
    for s in sections:
        s["score_total"] = max(1, round(int(s["score_total"]) * scale))
    diff = 100 - sum(int(s["score_total"]) for s in sections)
    if diff:
        sections[-1]["score_total"] = max(1, int(sections[-1]["score_total"]) + diff)


def generate_questions(llm: Any, spec: TemplateSpec, materials_text: str,
                       max_attempts: int = 2) -> tuple[bool, dict[str, Any], str]:
    """LLM 依据资料+模板结构出题。返回 (ok, data, error)。data.sections 与模板节一一对应。"""
    structure = _structure_text(spec)
    prompt = _EXAM_PROMPT.format(structure=structure, materials=materials_text)
    for _attempt in range(max(1, max_attempts)):
        try:
            if hasattr(llm, "chat"):
                raw = llm.chat([{"role": "user", "content": prompt}])
            else:  # 仅流式接口
                parts: list[str] = []
                for chunk in llm.chat_stream([{"role": "user", "content": prompt}]):
                    if chunk.choices and chunk.choices[0].delta.content:
                        parts.append(chunk.choices[0].delta.content)
                raw = "".join(parts)
        except Exception as e:  # noqa: BLE001
            return False, {}, f"LLM 调用失败: {e}"
        data = _extract_json(raw)
        if data is None:
            continue
        ok, err = _validate_sections(data, spec)
        if ok:
            return True, data, ""
    return False, {}, "AI 出卷结构校验未通过（重试后仍失败），请重试或检查模板分节"


def collect_materials(up_dir: str, material_file_ids: list[str]) -> str:
    """资料拼接：逐份提取文本并截断（docx/txt/pdf 均走 extract_text）。"""
    from luna_agent.engine.uploads import extract_text, upload_orig_path

    parts: list[str] = []
    used = 0
    for fid in material_file_ids or []:
        orig = upload_orig_path(up_dir, fid)
        if orig is None:
            continue
        ok, text = extract_text(orig, orig.suffix.lower())
        if not ok:
            parts.append(f"（资料 {orig.name} 提取失败: {text}）")
            continue
        text = text[:_MAX_MATERIAL_PER_FILE]
        remaining = _MAX_MATERIAL_TOTAL - used
        if remaining <= 0:
            break
        if len(text) > remaining:
            text = text[:remaining]
        used += len(text)
        parts.append(f"── 资料 {orig.name} ──\n{text}")
    return "\n\n".join(parts)


# ─────────────────────────── docx 写出 ───────────────────────────


def _clone_pPr(dst_p: Paragraph, src_p: Paragraph, drop_num: bool = False) -> None:
    """复制段落格式（pPr）；drop_num=True 时剥离 Word 自动编号（新题用显式文本题号）。

    CT_P.pPr 是只读 property——用 lxml insert 把 pPr 放到段落首子元素位置。
    """
    src_pPr = src_p._p.pPr
    if src_pPr is None:
        return
    new_pPr = copy.deepcopy(src_pPr)
    if drop_num:
        for el in new_pPr.findall(qn("w:numPr")):
            new_pPr.remove(el)
    old = dst_p._p.pPr
    if old is not None:
        dst_p._p.remove(old)
    dst_p._p.insert(0, new_pPr)


def _clone_rPr(dst_run, src_p: Paragraph) -> None:
    """复制首个 run 的字体格式（rPr）。CT_R.rPr 只读——用 lxml insert。"""
    for r in src_p.runs:
        if r._r.rPr is not None:
            new_rPr = copy.deepcopy(r._r.rPr)
            old = dst_run._r.rPr
            if old is not None:
                dst_run._r.remove(old)
            dst_run._r.insert(0, new_rPr)
            return


def _insert_para_after(anchor: Paragraph, text: str, style_src: Paragraph,
                       empty: bool = False) -> Paragraph:
    """在 anchor 之后插入新段落（复制样式源段落格式），返回新段落。"""
    new_p = OxmlElement("w:p")
    anchor._p.addnext(new_p)
    para = Paragraph(new_p, style_src._parent)
    _clone_pPr(para, style_src, drop_num=True)
    if not empty:
        run = para.add_run(text)
        _clone_rPr(run, style_src)
    return para


def _format_question_lines(qno: int, q: dict[str, Any], sec_type: str,
                           score: int) -> list[tuple[str, float]]:
    """题目 → 行序列 [(文本, 缩进级别)]。score 为本题分值。"""
    lines: list[tuple[str, float]] = []
    stem = str(q.get("stem", "")).strip()
    if sec_type == "judge" and "（" not in stem and "(" not in stem:
        stem += "（　　）"
    lines.append((f"{qno}. {stem}（{score}分）", 0))
    if sec_type == "choice":
        for opt in q.get("options") or []:
            lines.append((str(opt).strip(), 1))
    elif sec_type == "essay" or sec_type == "code":
        blank_lines = 5 if score >= 8 else (3 if score >= 4 else 2)
        for _ in range(blank_lines):
            lines.append(("", 0))
    return lines


def write_exam(spec: TemplateSpec, sections_data: list[dict[str, Any]],
               out_path: str | Path) -> None:
    """以模板为基底写出试卷：删除示例题区与答案区 → 分节插入新题（样式复制）。

    sections_data: generate_questions 产出的 data["sections"]（含 score_total 与 questions）。
    """
    doc = spec.doc
    # 1) 删除各节示例题区（首题号段 → 节尾）
    for sec in spec.sections:
        qstart = None
        for i, p in enumerate(sec.body_paras):
            if _QNUM_RE.match(_to_halfwidth(p.text.strip())):
                qstart = i
                break
        if qstart is not None:
            for p in sec.body_paras[qstart:]:
                p._p.getparent().remove(p._p)
    # 2) 删除卷尾答案区
    for p in spec.tail_paras:
        p._p.getparent().remove(p._p)
    # 3) 分节插入新题（显式文本题号；每题分值 = 节分值分摊，尾差给最后题）
    qno = 1
    for sec, sec_data in zip(spec.sections, sections_data):
        qs = sec_data.get("questions") or []
        if not qs:
            continue
        per = _distribute_score(len(qs), int(sec_data.get("score_total", 5 * len(qs))))
        anchor = sec.header_para
        for qi, q in enumerate(qs):
            for text, indent in _format_question_lines(qno, q, sec.type, per[qi]):
                anchor = _insert_para_after(anchor, text, sec.header_para, empty=(text == ""))
                if indent:
                    anchor.paragraph_format.left_indent = int(0.75 * 2.54 * 36000)
            qno += 1
    doc.save(str(out_path))


def _distribute_score(count: int, score_total: int) -> list[int]:
    """把节总分分摊为每题分值（0.5 精度，尾差给最后一题）。"""
    if count <= 0:
        return []
    base = round(score_total * 2 / count) / 2
    if base < 0.5:
        base = 0.5
    per = [int(base) if base == int(base) else base for _ in range(count)]
    diff = score_total - sum(per)
    if diff:
        per[-1] = round((per[-1] + diff) * 2) / 2
    return per


def write_answer(spec: TemplateSpec, sections_data: list[dict[str, Any]],
                 out_path: str | Path) -> None:
    """独立答案 docx：默认样式，简洁呈现（节 → 题号+答案+解析）。"""
    doc = Document()
    doc.add_heading(f"{spec.title} 参考答案与解析", level=1)
    qno = 1
    for sec, sec_data in zip(spec.sections, sections_data):
        qs = sec_data.get("questions") or []
        if not qs:
            continue
        p = doc.add_paragraph()
        p.add_run(sec.title).bold = True
        for q in qs:
            answer = str(q.get("answer", "")).strip()
            explanation = str(q.get("explanation", "")).strip()
            line = f"{qno}. {answer}"
            if explanation:
                line += f"（{explanation}）"
            doc.add_paragraph(line)
            qno += 1
    doc.save(str(out_path))
