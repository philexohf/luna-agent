"""批量批改测试 — 标准答案表/答题卷解析/四题型判定/统计/CSV/报告（v2.18）。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.grader import (  # noqa: E402
    build_grade_report,
    build_scores_csv,
    grade_one,
    grade_sheets,
    normalize_answer,
    parse_answer_sheet,
    parse_standard,
)

STD = (
    "1|choice|A\n"
    "2|judge|对\n"
    "3|blank|3.14|π\n"
    "4|blank|北京;长城\n"
    "5|essay|光合作用,叶绿体,二氧化碳\n"
    "6|choice|C|score:2\n"
)

STD_MD = (
    "# 标准答案\n"
    "1. A | choice\n"
    "2. 对 | judge\n"
    "3. 3.14/π | blank\n"
    "4. 北京;长城 | blank\n"
    "5. 光合作用,叶绿体,二氧化碳 | essay | score:2\n"
    "6. C\n"
)


class TestParseStandard:
    def test_full_parse(self):
        items = parse_standard(STD)
        assert [it["no"] for it in items] == [1, 2, 3, 4, 5, 6]
        assert items[0] == {"no": 1, "type": "choice", "answers": ["A"], "score": 1}
        assert items[3]["answers"] == ["北京;长城"]  # 多空
        assert items[5]["score"] == 2

    def test_md_format_with_type_annotation(self):
        items = parse_standard(STD_MD)
        assert [it["no"] for it in items] == [1, 2, 3, 4, 5, 6]
        assert items[0]["type"] == "choice" and items[0]["answers"] == ["A"]
        assert items[2]["answers"] == ["3.14/π"]  # / 分隔多可接受
        assert items[4]["type"] == "essay" and items[4]["score"] == 2
        assert items[5]["type"] == "choice"  # 未标注 → 字母推导

    def test_type_inference(self):
        items = parse_standard("1. A\n2. 对\n3. 3.14\n4. 光合作用,叶绿体\n")
        types = {it["no"]: it["type"] for it in items}
        assert types == {1: "choice", 2: "judge", 3: "blank", 4: "essay"}

    def test_ignores_comments_and_bad_lines(self):
        items = parse_standard("# 注释\n\n1|choice|A\nbad line\n2|nope|X\n")
        assert len(items) == 1 and items[0]["no"] == 1

    def test_empty(self):
        assert parse_standard("") == []


class TestParseAnswerSheet:
    def test_sequential(self):
        sheet = parse_answer_sheet("# 答题卷\n1. A\n2. 对\n3. 3.14\n4. 光合作用释放氧气\n")
        assert sheet == {1: "A", 2: "对", 3: "3.14", 4: "光合作用释放氧气"}

    def test_various_separators(self):
        sheet = parse_answer_sheet("1、A\n2) 对\n3）错\n4: 3.14\n")
        assert sheet[1] == "A" and sheet[2] == "对" and sheet[3] == "错" and sheet[4] == "3.14"

    def test_multiline_essay(self):
        sheet = parse_answer_sheet("4. 光合作用释放氧气\n发生在叶绿体\n5. 下一题")
        assert sheet[4] == "光合作用释放氧气\n发生在叶绿体"
        assert sheet[5] == "下一题"

    def test_missing_question(self):
        sheet = parse_answer_sheet("1. A\n3. C\n")
        assert 2 not in sheet


class TestGradeOne:
    def test_choice_norm(self):
        assert grade_one("choice", "a", ["A"]) is True
        assert grade_one("choice", "B", ["A"]) is False

    def test_judge_norm(self):
        assert grade_one("judge", "√", ["对"]) is True
        assert grade_one("judge", "T", ["对"]) is True
        assert grade_one("judge", "错", ["对"]) is False

    def test_blank_multi_acceptable(self):
        assert grade_one("blank", "3.140", ["3.14/π"]) is True  # 数值归一 + / 多可接受
        assert grade_one("blank", "π", ["3.14/π"]) is True
        assert grade_one("blank", "2.0", ["3.14/π"]) is False

    def test_blank_multi_blanks(self):
        assert grade_one("blank", "北京;长城", ["北京;长城"]) is True
        assert grade_one("blank", "北京;故宫", ["北京;长城"]) is False

    def test_essay_keywords(self):
        assert grade_one("essay", "光合作用在叶绿体中进行，吸收二氧化碳。", ["光合作用,叶绿体,二氧化碳"]) is True
        assert grade_one("essay", "植物需要水。", ["光合作用,叶绿体,二氧化碳"]) is False

    def test_empty_answer_is_wrong(self):
        assert grade_one("choice", "", ["A"]) is False
        assert grade_one("choice", "  ", ["A"]) is False


class TestGradeSheetsAndOutputs:
    def test_full_flow(self):
        std = parse_standard(STD)
        zs = parse_answer_sheet("1. A\n2. 对\n3. 3.14\n4. 北京;长城\n5. 光合作用释放氧气，发生在叶绿体。\n6. C")
        ls = parse_answer_sheet("1. B\n2. ×\n3. π\n4. 北京;故宫\n5. 光合作用需要阳光。\n6. c")
        res = grade_sheets(std, [{"name": "张三", "answers": zs}, {"name": "李四", "answers": ls}])
        zr = res["rows"][0]
        assert zr["name"] == "张三" and zr["score"] == 7 and zr["max"] == 7
        lr = next(r for r in res["rows"] if r["name"] == "李四")
        assert lr["score"] == 3  # 题3/题6 对（π、小写 c 归一）
        assert res["stats"]["n"] == 2
        assert res["stats"]["avg_score"] == 5.0
        assert res["stats"]["top_wrong"][0]["no"] == 1

    def test_scores_csv_format(self):
        std = parse_standard(STD)
        res = grade_sheets(std, [{"name": "张三", "answers": parse_answer_sheet("1. A\n2. 对\n3. 3.14\n4. 北京;长城\n5. 光合作用释放氧气，发生在叶绿体。\n6. C")}])
        csv_text = build_scores_csv(std, res)
        assert csv_text.startswith("\ufeff")  # UTF-8 BOM
        lines = csv_text.splitlines()
        assert "学生名,题1,题2,题3,题4,题5,题6,总分,正确率" in lines[0]
        assert "张三,1,1,1,1,1,1,7,100.0%" in lines[1]

    def test_csv_formula_injection_escaped(self):
        """审核 P2-2：学生名以 =+-@ 开头时前缀单引号，Excel 不执行公式。"""
        std = parse_standard(STD)
        res = grade_sheets(
            std,
            [{"name": "=cmd|' /C calc'!A0", "answers": parse_answer_sheet("1. A\n2. 对\n3. 3.14\n4. 北京;长城\n5. 光合作用释放氧气，发生在叶绿体。\n6. C")}],
        )
        csv_text = build_scores_csv(std, res).replace("\ufeff", "")
        data_line = csv_text.splitlines()[1]
        assert data_line.startswith("'=cmd")
        assert not data_line.startswith("=cmd")

    def test_report_structure(self):
        std = parse_standard(STD)
        res = grade_sheets(std, [{"name": "张三", "answers": parse_answer_sheet("1. A\n2. 对\n3. 3.14\n4. 北京;长城\n5. 光合作用释放氧气，发生在叶绿体。\n6. C")}])
        report = build_grade_report(std, res)
        assert "# 班级批改汇总" in report
        assert "| 张三 | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 7 | 100.0% |" in report
        assert "关键词判分" in report


class TestNormalize:
    def test_fullwidth_and_case(self):
        assert normalize_answer("Ａ") == "a"
        assert normalize_answer("　A ") == "a"

    def test_numeric(self):
        assert normalize_answer("1.0") == "1"
        assert normalize_answer("３.14") == "3.14"
