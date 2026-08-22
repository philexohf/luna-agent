"""模板驱动教案生成（教学事务工具箱，v2.26）。

输入：docx 教案模板（栏目标题 + 填写区）+ 课程名称（必填）+ 课程大纲/资料（可选）。
- 有资料：按资料内容编写教案（覆盖大纲章节/知识点）；
- 无资料：LLM 按课程名称自动生成（内容为合理推定，老师自行审核——用户已确认不要求完全准确）。

输出：以模板为基底写出的 docx 教案（保留模板版式；卷头「课题：____」自动填课程名；
表格型栏目保留原样不填）。模板无识别栏目 → 自由版式：LLM 生成标准教案全文写入。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph

from luna_agent.teaching.docx_util import insert_para_after
from luna_agent.teaching.grader import _to_halfwidth
from luna_agent.teaching.exam_template import _extract_json

# ── 栏目标题词表（可扩展：外部向 PLAN_SECTION_WORDS 追加即生效）──
_PLAN_SECTION_WORDS = (
    "教学目标", "知识与技能", "过程与方法", "情感态度与价值观", "情感态度",
    "教学重点", "教学难点", "教学重难点", "教学关键", "教学方法", "学法指导",
    "教具准备", "教学准备", "课时安排", "教学过程", "导入新课", "新授", "新课讲授",
    "巩固练习", "课堂练习", "课堂小结", "归纳总结", "板书设计", "课后作业",
    "作业布置", "教学反思", "教学评价", "课后反思", "拓展延伸", "教学后记",
)
PLAN_SECTION_WORDS: set[str] = set(_PLAN_SECTION_WORDS)

_PLAN_SECTION_MAX_LEN = 24

# 栏目正则随词表动态编译（词表可扩展：运行时增词即时生效）
_plan_re_key: tuple[str, ...] | None = None
_plan_re_cache: re.Pattern | None = None


def _plan_section_pattern() -> re.Pattern:
    global _plan_re_key, _plan_re_cache
    key = tuple(sorted(PLAN_SECTION_WORDS, key=len, reverse=True))
    if _plan_re_key != key:
        _plan_re_key = key
        # 行首栏目词（可带序号前缀）：「一、教学目标」「教学方法与教具」「课后作业与反思」
        # 只要行首是栏目词即识别为栏目（组合栏目/后缀内容均可）
        _plan_re_cache = re.compile(
            r"^(?:[（(]?[一二三四五六七八九十]+[）)]?\s*[、.]\s*)?(?:"
            + "|".join(re.escape(w) for w in key)
            + r")"
        )
    return _plan_re_cache

# 卷头「课题：____」填写行（行内匹配——行尾可能还有课时/教师等字段）
_TOPIC_FILL_RE = re.compile(r"^(课题|教学内容)[：:]\s*_{2,}")

# 材料截断预算（与出卷一致）
_MAX_MATERIAL_TOTAL = 60_000
_MAX_MATERIAL_PER_FILE = 12_000

_PLAN_PROMPT = """你是经验丰富的学科教师。请根据【教案模板栏目】与【编写素材】，编写一份完整教案。

【教案模板栏目】（与模板一一对应，按顺序输出全部栏目）：
{structure}

【编写素材】：
{materials}

要求：
1. 每个栏目输出该栏的完整内容（教学目标的条目、教学重难点的要点、教学过程的具体环节与时间分配等），内容充实、可直接用于教学。
2. {source_rule}
3. 仅输出一个 JSON 对象（不要代码块标记、不要注释、不要多余文字），格式：
{{"sections":[{{"title":"教学目标","content":"栏目完整内容（可多行，用 \\n 分隔）"}}]}}
4. 每栏 content 不得为空；栏数必须与模板一致。"""

_PLAN_FREE_PROMPT = """你是经验丰富的学科教师。请为课程「{course}」编写一份完整教案（Markdown 格式）。

要求：
1. 结构包含：一、教学目标（知识与技能/过程与方法/情感态度与价值观）；二、教学重难点；三、教学过程（导入/新授/巩固练习/小结，含时间分配）；四、板书设计；五、课后作业；六、教学反思。
2. 内容为基于课程名称的合理教学设计，可供教师审核修改。
3. 直接输出 Markdown，不要代码块标记、不要多余解释。"""


# ─────────────────────────── 模板解析 ───────────────────────────


class PlanSection:
    """教案栏目：标题段 + 内容区元素（段落或表格）。"""

    __slots__ = ("title", "header_para", "body_paras", "has_table")

    def __init__(self, title: str, header_para: Paragraph):
        self.title = title
        self.header_para = header_para
        self.body_paras: list[Paragraph] = []
        self.has_table = False

    def to_dict(self) -> dict[str, Any]:
        return {"title": self.title, "has_table": self.has_table}


class PlanSpec:
    """教案模板结构。mode: template=有栏目；free=自由版式（无识别栏目）。"""

    def __init__(self, doc: Document, title: str, header_paras: list[Paragraph],
                 sections: list[PlanSection]):
        self.doc = doc
        self.title = title
        self.header_paras = header_paras  # 卷头（栏目标题之前；含课题填写行）
        self.sections = sections

    @property
    def mode(self) -> str:
        return "template" if self.sections else "free"

    def to_preview(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "mode": self.mode,
            "sections": [s.to_dict() for s in self.sections],
        }


def _fill_topic_in_header(header_paras: list[Paragraph], course_name: str) -> int:
    """卷头「课题：____」行自动填课程名（用户确认推荐）。返回填充行数。

    判断用归一化文本（全角→半角），替换在原文本上进行（保留原标点样式）。
    """
    filled = 0
    for p in header_paras:
        norm = _to_halfwidth(p.text.strip())
        if _TOPIC_FILL_RE.match(norm):
            new_text = re.sub(r"(^(?:课题|教学内容)[：:]\s*)_+", r"\1" + course_name, p.text, count=1)
            for r in list(p.runs):
                r._r.getparent().remove(r._r)
            p.add_run(new_text)
            filled += 1
    return filled


def load_plan_spec(docx_path: str | Path) -> PlanSpec:
    """解析教案模板：按 body 顺序遍历段落+表格，识别栏目标题与内容区。"""
    doc = Document(str(docx_path))
    # 统一序列：段落与表格按文档顺序
    body = doc.element.body
    seq: list[tuple[str, Any]] = []
    for child in body.iterchildren():
        tag = child.tag
        if tag.endswith("}p"):
            seq.append(("p", Paragraph(child, doc)))
        elif tag.endswith("}tbl"):
            seq.append(("tbl", Table(child, doc)))

    sections: list[PlanSection] = []
    header: list[Paragraph] = []
    cur: PlanSection | None = None
    title = ""
    for kind, el in seq:
        if kind == "tbl":
            if cur is not None:
                cur.has_table = True  # 栏目内表格：保留不填
            continue
        text = _to_halfwidth(el.text.strip())
        if _plan_section_pattern().match(text) and len(text) <= _PLAN_SECTION_MAX_LEN:
            cur = PlanSection(text, el)
            sections.append(cur)
            continue
        if cur is None:
            header.append(el)
            if not title and text:
                title = text
        else:
            cur.body_paras.append(el)
    if not title:
        title = Path(docx_path).stem
    return PlanSpec(doc, title, header, sections)


# ─────────────────────────── 生成 ───────────────────────────


def _structure_text(spec: PlanSpec) -> str:
    return "\n".join(f"{s.title}（{'表格栏-保留模板' if s.has_table else '文本栏-生成内容'}）"
                     for s in spec.sections)


def _validate_sections(data: dict[str, Any], spec: PlanSpec) -> tuple[bool, str]:
    """栏目校验：数量一致、核心标题匹配（复用出卷的宽松匹配）、content 非空。"""
    from luna_agent.teaching.exam_template import _norm_section_title

    sections = data.get("sections")
    if not isinstance(sections, list) or not sections:
        return False, "AI 输出缺少 sections"
    if len(sections) != len(spec.sections):
        return False, f"栏目数量不匹配（模板 {len(spec.sections)} 栏，AI 输出 {len(sections)} 栏）"
    for out_sec, tpl_sec in zip(sections, spec.sections):
        ai_raw, ai_core = _norm_section_title(str(out_sec.get("title", "")))
        tpl_raw, tpl_core = _norm_section_title(tpl_sec.title)
        if not (ai_raw == tpl_raw or tpl_raw.startswith(ai_raw)
                or tpl_core.startswith(ai_core) or ai_core.startswith(tpl_core)):
            return False, f"栏目标题不一致（期望「{tpl_sec.title}」，AI 输出「{out_sec.get('title')}」）"
        if not str(out_sec.get("content", "")).strip():
            return False, f"「{tpl_sec.title}」内容为空"
    return True, ""


def generate_plan(llm: Any, spec: PlanSpec, course_name: str, materials_text: str,
                  max_attempts: int = 2) -> tuple[bool, dict[str, Any], str]:
    """LLM 按模板栏目生成教案。返回 (ok, data, error)。"""
    source_rule = (
        "内容必须基于《编写素材》（覆盖其中的章节/知识点/示例），不得编造素材之外的内容。"
        if materials_text.strip()
        else "无素材：请基于课程名称合理设计内容（允许推测，标注可审核），不得要求用户补充素材。"
    )
    prompt = _PLAN_PROMPT.format(
        structure=_structure_text(spec),
        materials=f"课程名称：{course_name}\n\n{materials_text}" if materials_text else f"课程名称：{course_name}",
        source_rule=source_rule,
    )
    for _attempt in range(max(1, max_attempts)):
        try:
            raw = llm.chat([{"role": "user", "content": prompt}]) if hasattr(llm, "chat") else _stream_chat(llm, prompt)
        except Exception as e:  # noqa: BLE001
            return False, {}, f"LLM 调用失败: {e}"
        data = _extract_json(raw)
        if data is None:
            continue
        ok, err = _validate_sections(data, spec)
        if ok:
            return True, data, ""
    return False, {}, "AI 教案校验未通过（重试后仍失败），请重试或检查模板栏目"


def generate_plan_free(llm: Any, course_name: str) -> tuple[bool, str, str]:
    """自由版式：LLM 生成标准教案 Markdown 全文。"""
    prompt = _PLAN_FREE_PROMPT.format(course=course_name)
    try:
        raw = llm.chat([{"role": "user", "content": prompt}]) if hasattr(llm, "chat") else _stream_chat(llm, prompt)
    except Exception as e:  # noqa: BLE001
        return False, "", f"LLM 调用失败: {e}"
    text = (raw or "").strip()
    if not text:
        return False, "", "AI 未生成内容，请重试"
    return True, text, ""


def _stream_chat(llm, prompt: str) -> str:
    parts: list[str] = []
    for chunk in llm.chat_stream([{"role": "user", "content": prompt}]):
        if chunk.choices and chunk.choices[0].delta.content:
            parts.append(chunk.choices[0].delta.content)
    return "".join(parts)


def collect_plan_materials(up_dir: str, material_file_ids: list[str]) -> str:
    """课程大纲/资料拼接（与出卷相同的截断策略）。"""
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


def write_plan_docx(spec: PlanSpec, data: dict[str, Any], course_name: str,
                    out_path: str | Path) -> None:
    """以模板为基底写出教案：卷头填课题 → 栏目内容区替换为 AI 内容（表格栏保留）。"""
    doc = spec.doc
    # 1) 卷头课题填写行
    _fill_topic_in_header(spec.header_paras, course_name)
    # 2) 删除各文本栏目原内容区（表格栏不动）
    for sec in spec.sections:
        if sec.has_table:
            continue
        for p in sec.body_paras:
            p._p.getparent().remove(p._p)
    # 3) 栏目内容写入（按 \n 拆段，样式复制自栏目标题）
    for sec, sec_data in zip(spec.sections, data.get("sections") or []):
        if sec.has_table:
            continue
        content = str(sec_data.get("content", "")).strip()
        if not content:
            continue
        anchor = sec.header_para
        for line in content.split("\n"):
            line = line.rstrip()
            anchor = insert_para_after(anchor, line, sec.header_para, empty=(line == ""))
    doc.save(str(out_path))


def write_plan_free_docx(spec: PlanSpec, plan_md: str, course_name: str,
                         out_path: str | Path) -> None:
    """自由版式写出：标题后插入全文段落（按行拆分）。"""
    doc = spec.doc
    _fill_topic_in_header(spec.header_paras, course_name)
    anchor = spec.header_paras[-1] if spec.header_paras else None
    if anchor is None:
        doc.save(str(out_path))
        return
    style_src = anchor
    for line in plan_md.split("\n"):
        line = line.rstrip()
        anchor = insert_para_after(anchor, line, style_src, empty=(line == ""))
    doc.save(str(out_path))
