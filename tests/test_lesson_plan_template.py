"""模板驱动教案生成测试（v2.26）：栏目解析 / 生成校验 / docx 写出（含表格栏保留与课题填充）。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.lesson_plan_template import (
    PLAN_SECTION_WORDS, collect_plan_materials, generate_plan, generate_plan_free,
    load_plan_spec, write_plan_docx, write_plan_free_docx,
)


def _make_plan_template(path: Path, with_table: bool = True) -> Path:
    """教案模板：卷头（课题填写行）+ 文本栏目 + 表格栏目（教学过程）+ 文本栏目。"""
    from docx import Document

    doc = Document()
    doc.add_heading("教案", level=1)
    doc.add_paragraph("课题：____　　课时：1　　授课教师：____")
    doc.add_paragraph("一、教学目标")
    doc.add_paragraph("（填写教学目标）")
    doc.add_paragraph("二、教学重难点")
    doc.add_paragraph("重点：____　难点：____")
    if with_table:
        doc.add_paragraph("三、教学过程")
        t = doc.add_table(rows=2, cols=2)
        t.cell(0, 0).text = "环节"
        t.cell(0, 1).text = "内容"
        t.cell(1, 0).text = "导入"
        t.cell(1, 1).text = "（填写）"
        doc.add_paragraph("四、课后作业")
    else:
        doc.add_paragraph("三、教学过程")
        doc.add_paragraph("（填写教学过程）")
        doc.add_paragraph("四、课后作业")
    doc.add_paragraph("五、教学反思")
    doc.save(str(path))
    return path


def _fake_data() -> dict:
    return {"sections": [
        {"title": "一、教学目标", "content": "1. 掌握有理数加减法法则。\n2. 能运用法则简便计算。"},
        {"title": "二、教学重难点", "content": "重点：异号相加法则。\n难点：符号的确定。"},
        {"title": "三、教学过程", "content": "导入（5分钟）：复习旧知。\n新授（20分钟）：讲解法则。"},
        {"title": "四、课后作业", "content": "必做：练习 1-5 题。"},
        {"title": "五、教学反思", "content": "关注符号混淆问题。"},
    ]}


class FakeLLM:
    def __init__(self, data):
        self._data = data

    def chat(self, messages):
        return json.dumps(self._data, ensure_ascii=False)


class TestPlanParse:
    def test_sections_and_table(self, tmp_path):
        spec = load_plan_spec(_make_plan_template(tmp_path / "p.docx"))
        assert spec.mode == "template"
        assert [s.title for s in spec.sections] == [
            "一、教学目标", "二、教学重难点", "三、教学过程", "四、课后作业", "五、教学反思",
        ]
        assert spec.sections[2].has_table is True
        assert spec.sections[0].has_table is False
        # 卷头含课题填写行
        assert any("课题" in p.text for p in spec.header_paras)

    def test_no_table_section(self, tmp_path):
        spec = load_spec = load_plan_spec(_make_plan_template(tmp_path / "p2.docx", with_table=False))
        assert all(not s.has_table for s in spec.sections)

    def test_free_mode(self, tmp_path):
        from docx import Document

        path = tmp_path / "free.docx"
        doc = Document()
        doc.add_paragraph("通用教案模板")
        doc.add_paragraph("（此处填写）")
        doc.save(str(path))
        spec = load_plan_spec(str(path))
        assert spec.mode == "free"

    def test_section_words_extensible(self, tmp_path):
        before = "自定义栏目" not in PLAN_SECTION_WORDS
        PLAN_SECTION_WORDS.add("自定义栏目")
        try:
            from luna_agent.teaching.lesson_plan_template import load_plan_spec as lp

            from docx import Document

            # 写在 tmp_path：曾直写 tests/_tmp_ext.docx，失败时会泄漏进仓库
            # （tests/ 未被 .gitignore 覆盖，有误提交风险）
            path = tmp_path / "_tmp_ext.docx"
            doc = Document()
            doc.add_paragraph("自定义栏目")
            doc.save(str(path))
            spec = lp(str(path))
            assert any("自定义栏目" in s.title for s in spec.sections)
        finally:
            PLAN_SECTION_WORDS.discard("自定义栏目")
        assert before


class TestGenerate:
    def test_valid(self, tmp_path):
        spec = load_plan_spec(_make_plan_template(tmp_path / "p.docx"))
        ok, data, err = generate_plan(FakeLLM(_fake_data()), spec, "有理数的加减法", "")
        assert ok and not err
        assert len(data["sections"]) == 5

    def test_wrong_count_rejected(self, tmp_path):
        spec = load_plan_spec(_make_plan_template(tmp_path / "p.docx"))
        bad = _fake_data()
        bad["sections"] = bad["sections"][:3]
        ok, _, err = generate_plan(FakeLLM(bad), spec, "课程", "")
        assert not ok and "校验未通过" in err

    def test_empty_content_rejected(self, tmp_path):
        spec = load_plan_spec(_make_plan_template(tmp_path / "p.docx"))
        bad = _fake_data()
        bad["sections"][0]["content"] = "  "
        ok, _, err = generate_plan(FakeLLM(bad), spec, "课程", "")
        assert not ok and "校验未通过" in err


class TestWriteDocx:
    def test_roundtrip_with_table(self, tmp_path):
        spec = load_plan_spec(_make_plan_template(tmp_path / "p.docx"))
        data = _fake_data()
        out = tmp_path / "out.docx"
        write_plan_docx(spec, data, "有理数的加减法", out)

        from docx import Document

        texts = [p.text for p in Document(str(out)).paragraphs]
        assert any("课题：有理数的加减法" in t for t in texts), "课题未自动填"
        assert any("1. 掌握有理数加减法法则。" in t for t in texts), "教学目标内容未写入"
        assert any("重点：异号相加法则。" in t for t in texts), "重难点内容未写入"
        assert not any("（填写教学目标）" in t for t in texts), "占位未删除"
        # 表格栏：内容不写入、表格保留
        assert not any("导入（5分钟）" in t for t in texts)
        d = Document(str(out))
        assert d.tables and d.tables[0].cell(0, 0).text == "环节"
        # 课后作业栏内容写入（表格后的栏目锚点链正确）
        assert any("必做：练习 1-5 题。" in t for t in texts)

    def test_roundtrip_no_table(self, tmp_path):
        spec = load_plan_spec(_make_plan_template(tmp_path / "p2.docx", with_table=False))
        data = _fake_data()
        out = tmp_path / "out2.docx"
        write_plan_docx(spec, data, "课程A", out)

        from docx import Document

        texts = [p.text for p in Document(str(out)).paragraphs]
        assert any("导入（5分钟）：复习旧知。" in t for t in texts)

    def test_free_mode_write(self, tmp_path):
        from docx import Document

        path = tmp_path / "free.docx"
        doc = Document()
        doc.add_paragraph("通用教案模板")
        doc.add_paragraph("（此处填写）")
        doc.save(str(path))
        spec = load_plan_spec(str(path))
        out = tmp_path / "free-out.docx"
        write_plan_free_docx(spec, "# 一元二次方程教案\n## 一、教学目标\n1. 会解一元二次方程。", "一元二次方程", out)
        texts = [p.text for p in Document(str(out)).paragraphs]
        assert any("## 一、教学目标" in t for t in texts)
        assert any("1. 会解一元二次方程。" in t for t in texts)


class TestMaterials:
    def test_empty(self, tmp_path):
        assert collect_plan_materials(str(tmp_path), []) == ""

    def test_text_loaded(self, tmp_path):
        from luna_agent.engine.uploads import save_upload

        ok, fid, _ = save_upload(str(tmp_path), "大纲.txt", "第一章 有理数\n第二章 整式".encode("utf-8"),
                                 {"max_size_mb": 10})
        assert ok
        text = collect_plan_materials(str(tmp_path), [fid])
        assert "第一章 有理数" in text
