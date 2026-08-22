"""模板驱动出卷测试（v2.26）：模板解析 / LLM JSON 容错 / 100 分归一 / docx 写出读回。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.exam_template import (
    _extract_json, _normalize_scores, collect_materials, generate_questions,
    load_spec, write_answer, write_exam,
)

SCORE_TOTAL = 0


def _make_sample_template(path: Path) -> Path:
    """样例卷模板：卷头 + 2 节（选择题每题3分共18分 / 解答题共22分）+ 答案区。"""
    from docx import Document

    doc = Document()
    doc.add_heading("七年级数学单元测试", level=1)
    doc.add_paragraph("姓名：__________ 班级：__________ 总分：100分")
    doc.add_paragraph("一、选择题（每题3分，共18分）")
    doc.add_paragraph("1. 示例题一（3分）")
    doc.add_paragraph("A. x  B. y")
    doc.add_paragraph("2. 示例题二（3分）")
    doc.add_paragraph("A. a  B. b")
    doc.add_paragraph("二、解答题（共22分）")
    doc.add_paragraph("3. 示例解答题（10分）")
    doc.add_paragraph("4. 示例解答题（12分）")
    doc.add_paragraph("参考答案")
    doc.add_paragraph("1. A  2. B  3. 略  4. 略")
    doc.save(str(path))
    return path


def _make_blank_template(path: Path) -> Path:
    """空模板：只有题型分节标题。"""
    from docx import Document

    doc = Document()
    doc.add_paragraph("期末检测")
    doc.add_paragraph("一、填空题")
    doc.add_paragraph("二、应用题")
    doc.save(str(path))
    return path


def _fake_data() -> dict:
    return {"sections": [
        {"title": "一、选择题（每题3分，共18分）", "score_total": 18, "questions": [
            {"stem": f"选择题第{i}题", "options": ["A. a", "B. b"], "answer": "A", "explanation": "解析"}
            for i in range(6)
        ]},
        {"title": "二、解答题（共22分）", "score_total": 22, "questions": [
            {"stem": "解答题一", "answer": "要点", "explanation": "解析"},
            {"stem": "解答题二", "answer": "要点", "explanation": "解析"},
        ]},
    ]}


class FakeLLM:
    def __init__(self, data):
        self._data = data

    def chat(self, messages):
        return json.dumps(self._data, ensure_ascii=False)


class TestTemplateParse:
    def test_sample_template(self, tmp_path):
        spec = load_spec(_make_sample_template(tmp_path / "sample.docx"))
        assert spec.mode == "sample"
        assert spec.title == "七年级数学单元测试"
        # spec.title 经全半角归一（（）→() 等）
        assert [s.title for s in spec.sections] == ["一、选择题(每题3分,共18分)", "二、解答题(共22分)"]
        assert spec.sections[0].type == "choice"
        assert spec.sections[0].score_per == 3
        assert spec.sections[0].score_total == 18
        assert spec.sections[0].sample_count() == 2
        assert spec.sections[1].type == "essay"

    def test_blank_template(self, tmp_path):
        spec = load_spec(_make_blank_template(tmp_path / "blank.docx"))
        assert spec.mode == "blank"
        assert spec.sections[0].sample_count() == 0
        assert spec.sections[1].type == "essay"

    def test_no_seq_section_titles(self, tmp_path):
        """真实模板兼容：无序号节标题（「简答题（35分）」「综合题。（35分）」）。"""
        from docx import Document

        path = tmp_path / "real.docx"
        doc = Document()
        doc.add_paragraph("学号__姓名__成绩____")
        doc.add_paragraph("简答题（35分）")
        doc.add_paragraph("1．示例题（5分）")
        doc.add_paragraph("二、 程序题（50分）")
        doc.add_paragraph("综合题。（35分）")
        doc.save(str(path))
        spec = load_spec(str(path))
        assert [s.title for s in spec.sections] == ["简答题(35分)", "二、 程序题(50分)", "综合题。(35分)"]
        assert spec.mode == "sample"
        assert spec.sections[0].score_total == 35

    def test_preview_dict(self, tmp_path):
        spec = load_spec(_make_sample_template(tmp_path / "s.docx"))
        preview = spec.to_preview()
        assert preview["mode"] == "sample"
        assert preview["question_count"] == 4


class TestJsonExtract:
    def test_code_fence(self):
        assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}

    def test_trailing_text(self):
        assert _extract_json('好的，结果如下 {"sections": []} 完成') == {"sections": []}

    def test_invalid(self):
        assert _extract_json("没有 JSON") is None
        assert _extract_json('{"a": 1') is None


class TestScoreNormalize:
    def test_already_100(self):
        data = {"sections": [{"score_total": 40}, {"score_total": 60}]}
        _normalize_scores(data)
        assert sum(s["score_total"] for s in data["sections"]) == 100

    def test_scale_to_100_blank_template(self, tmp_path):
        """空模板（无分值注）→ 按比例归一 100。"""
        spec = load_spec(_make_blank_template(tmp_path / "blank.docx"))
        data = {"sections": [{"score_total": 33}, {"score_total": 17}]}
        _normalize_scores(data, spec)
        assert sum(s["score_total"] for s in data["sections"]) == 100
        assert all(s["score_total"] >= 1 for s in data["sections"])

    def test_template_scores_scaled_to_100(self, tmp_path):
        """模板注有分值但合计≠100 → 按比例缩放至 100（18+22=40 → 45+55）。"""
        spec = load_spec(_make_sample_template(tmp_path / "s.docx"))
        data = {"sections": [{"score_total": 18}, {"score_total": 22}]}
        _normalize_scores(data, spec)
        assert sum(s["score_total"] for s in data["sections"]) == 100
        assert [s["score_total"] for s in data["sections"]] == [45, 55]

    def test_template_scores_kept_when_100(self, tmp_path):
        """模板合计正好 100 → 原样保留。"""
        spec = load_spec(_make_blank_template(tmp_path / "b.docx"))
        data = {"sections": [{"score_total": 30}, {"score_total": 70}]}
        _normalize_scores(data, spec)
        assert [s["score_total"] for s in data["sections"]] == [30, 70]

    def test_scale_uses_llm_scores_without_spec(self):
        data = {"sections": [{"score_total": 33}, {"score_total": 17}]}
        _normalize_scores(data)
        assert sum(s["score_total"] for s in data["sections"]) == 100


class TestGenerate:
    def test_valid_data_passes(self, tmp_path):
        spec = load_spec(_make_sample_template(tmp_path / "s.docx"))
        ok, data, err = generate_questions(FakeLLM(_fake_data()), spec, "资料内容")
        assert ok and not err
        assert len(data["sections"]) == 2

    def test_wrong_section_title_rejected(self, tmp_path):
        spec = load_spec(_make_sample_template(tmp_path / "s.docx"))
        bad = _fake_data()
        bad["sections"][0]["title"] = "一、改错题"
        ok, _, err = generate_questions(FakeLLM(bad), spec, "资料")
        assert not ok and "校验未通过" in err

    def test_bad_json_retries(self, tmp_path):
        spec = load_spec(_make_sample_template(tmp_path / "s.docx"))

        class FlakyLLM:
            def __init__(self):
                self.n = 0

            def chat(self, messages):
                self.n += 1
                if self.n == 1:
                    return "我思考一下……（没有 JSON）"
                return json.dumps(_fake_data(), ensure_ascii=False)

        ok, _, _ = generate_questions(FlakyLLM(), spec, "资料")
        assert ok


class TestWriteDocx:
    def test_exam_and_answer_roundtrip(self, tmp_path):
        spec = load_spec(_make_sample_template(tmp_path / "sample.docx"))
        data = _fake_data()
        _normalize_scores(data, spec)
        exam_out = tmp_path / "exam.docx"
        answer_out = tmp_path / "answer.docx"
        write_exam(spec, data["sections"], exam_out)
        write_answer(spec, data["sections"], answer_out)

        from docx import Document

        texts = [p.text for p in Document(str(exam_out)).paragraphs]
        # 卷头与分节保留、示例题与答案区删除、新题与分值写入
        assert texts[0] == "七年级数学单元测试"
        assert any("一、选择题（每题3分，共18分）" in t for t in texts)
        assert any("1. 选择题第0题（7.5分）" in t for t in texts)
        assert any("6. 选择题第5题（7.5分）" in t for t in texts)
        assert any("7. 解答题一（27.5分）" in t for t in texts)
        assert any("8. 解答题二（27.5分）" in t for t in texts)
        assert not any("示例" in t for t in texts)
        assert not any("参考答案" in t for t in texts)
        assert any(t.strip() == "A. a" for t in texts)

        atexts = [p.text for p in Document(str(answer_out)).paragraphs]
        assert atexts[0] == "七年级数学单元测试 参考答案与解析"
        assert any("1. A（解析）" in t for t in atexts)
        assert any("7. 要点（解析）" in t for t in atexts)

    def test_blank_template_write(self, tmp_path):
        spec = load_spec(_make_blank_template(tmp_path / "blank.docx"))
        data = {"sections": [
            {"title": "一、填空题", "score_total": 30, "questions": [
                {"stem": "填空 ____ 题", "answer": "答案", "explanation": "解析"} for _ in range(15)
            ]},
            {"title": "二、应用题", "score_total": 70, "questions": [
                {"stem": "应用题", "answer": "要点", "explanation": "解析"} for _ in range(7)
            ]},
        ]}
        out = tmp_path / "blank-exam.docx"
        write_exam(spec, data["sections"], out)

        from docx import Document

        texts = [p.text for p in Document(str(out)).paragraphs]
        assert any("1. 填空 ____ 题（2分）" in t for t in texts)
        assert any("一、填空题" in t for t in texts)
        assert any("二、应用题" in t for t in texts)


class TestMaterials:
    def test_empty_list(self, tmp_path):
        assert collect_materials(str(tmp_path), []) == ""

    def test_missing_file_skipped(self, tmp_path):
        text = collect_materials(str(tmp_path), ["000000000000"])
        assert text == ""

    def test_text_file_loaded(self, tmp_path):
        from luna_agent.engine.uploads import save_upload

        ok, fid, _ = save_upload(str(tmp_path), "教程.txt", "有理数加减法教程内容".encode("utf-8"),
                                 {"max_size_mb": 10})
        assert ok
        text = collect_materials(str(tmp_path), [fid])
        assert "有理数加减法教程内容" in text
