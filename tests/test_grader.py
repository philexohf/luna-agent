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
        """多行问答题：答案取题号行后至下一题号行前全文（全局续号）。"""
        sheet = parse_answer_sheet("1. 光合作用释放氧气\n发生在叶绿体\n2. 下一题")
        assert sheet[1] == "光合作用释放氧气\n发生在叶绿体"
        assert sheet[2] == "下一题"

    def test_missing_question(self):
        sheet = parse_answer_sheet("1. A\n3. C\n")
        assert 1 in sheet and 2 in sheet  # 全局续号：行内 3 → 全局 2
        assert sheet[2] == "C"

    def test_docx_extracted_text_compatible(self):
        """v2.18：Word 提取文本（段落+表格单元格顺序拼接）直接可解析，解析器零改动。"""
        text = "# 答题卷 - 张三\n1. A\n2. 对\n3. 3.14\n4. 光合作用释放氧气\n5. C\n"
        sheet = parse_answer_sheet(text)
        assert sheet == {1: "A", 2: "对", 3: "3.14", 4: "光合作用释放氧气", 5: "C"}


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
        assert "AI 判分" in report  # 主观题标注（essay 题存在）


class TestNormalize:
    def test_fullwidth_and_case(self):
        assert normalize_answer("Ａ") == "a"
        assert normalize_answer("　A ") == "a"

    def test_numeric(self):
        assert normalize_answer("1.0") == "1"
        assert normalize_answer("３.14") == "3.14"


# 真实期末考试卷结构（v2.19 回归：标准答案「标准答案：」标记/题注分值/大题标题/
# 答案区分点与题号同构/程序题整体单元/全局续号对齐）
REAL_STD = (
    "人工智能开发框架应用期末考试标准答案（2024～2025-2 A卷）\n"
    "考试科目\n人工智能开发框架应用\n考试时间\n90分钟\n"
    "一、简答题（共3小题，总计15分）\n"
    "1、（5分）简述计算图的概念\n"
    "标准答案：\n"
    "（1）计算图概念：计算图是深度学习框架中用于表示和执行计算的核心工具\n"
    "（2）动态计算图优势：调试便捷\n"
    "2、（5分）简述提升模型性能的方法\n"
    "标准答案：\n"
    "1. 数据预处理：清洗数据集\n"
    "2. 数据增强：扩充训练数据\n"
    "3.（5分）MNIST训练集99%验证集85%\n"
    "标准答案：\n"
    "一、核心原因\n"
    "1. 严重过拟合：模型过度记忆训练样本\n"
    "二、改进方案\n"
    "1. 数据增强：对训练样本旋转平移\n"
    "二、程序题（共6小题，总计50分）\n"
    "答题要求：提交完整可运行代码和运行结果截图\n"
    "（1）TensorFlow版本输出\n"
    "参考代码：\n"
    "python\n"
    "import tensorflow as tf\n"
    "print(tf.__version__)\n"
    "运行结果：TensorFlow版本:2.18.0\n"
    "三、综合题（总计35分）自定义Keras线性回归模型\n"
    "完整标准答案代码：\n"
    "python\n"
    "import tensorflow as tf\n"
    "model = tf.keras.Sequential()\n"
    "运行结果说明及得分点：\n"
    "1. 数据可视化：成功生成散点图\n"
    "2. 模型训练：损失收敛\n"
)

REAL_SHEET = (
    "上海城建职业学院期末考试答题卡(学期：2024～2025-2)\n"
    "考试科目\n人工智能开发框架应用\n考试时间\n90分钟\n"
    "简答题（15分）\n"
    "1、\n"
    "计算图是描述数学运算的有向无环图，节点代表运算操作\n"
    "2、\n"
    "学习率，过高：可能导致震荡\n"
    "3、\n"
    "原因：过拟合，模型过于复杂\n"
    "二、 程序题（50分）\n"
    "（1）\n（2）\n（3）\n"
    "综合题。（35分）\n"
    "请将全部代码和运行结果截图附在该题后面的空白处。\n"
)


class TestRealExamFormat:
    def test_standard_answer_parsed(self):
        items = parse_standard(REAL_STD)
        # 卷头丢弃；简答 3 题（5 分题注）；程序题整体 50 分；综合题 35 分
        assert [(it["no"], it["type"], it["score"]) for it in items] == [
            (1, "essay", 5), (2, "essay", 5), (3, "essay", 5),
            (4, "code", 50), (5, "essay", 35),
        ]
        # 题1 答案为「标准答案：」后的内容（非题干行）
        assert items[0]["answers"][0].startswith("（1）计算图概念")
        # 题2 答案区分点（1. 数据预处理）未被误切为新题，且并入题2 答案
        assert any("数据预处理" in a for a in items[1]["answers"])
        # 题3 答案区分点（一、核心原因 / 1. 严重过拟合）并入题3
        assert any("严重过拟合" in a for a in items[2]["answers"])
        # 程序题答案含参考代码
        assert any("import tensorflow" in a for a in items[3]["answers"])

    def test_answer_sheet_aligned(self):
        sheet = parse_answer_sheet(REAL_SHEET)
        # 全局续号与标准答案对齐：1/2/3 简答、4 程序题、5 综合题
        assert list(sheet.keys()) == [1, 2, 3, 4, 5]
        assert sheet[1].startswith("计算图是描述数学运算")
        assert sheet[3].startswith("原因：过拟合")
        # 程序题为占位（（1）（2）（3））
        from luna_agent.teaching.ai_grading import is_placeholder
        assert is_placeholder(sheet[4]) is True

    def test_mixed_subjective_objective(self):
        """主观+客观混合卷：客观程序化、主观走 LLM（端点层分流）。"""
        std_text = "1. A | choice\n2. 对 | judge\n3. 光合作用,叶绿体 | essay | score:4\n"
        items = parse_standard(std_text)
        assert [it["type"] for it in items] == ["choice", "judge", "essay"]
        assert items[2]["score"] == 4

    def test_bare_section_title_without_score(self):
        """v2.21 P3-4：无分值大题标题（三、简答题）也识别——section 标签保留（AI 判分显示大题名）。"""
        text = (
            "三、简答题\n"
            "1、（5分）简述计算图的概念\n"
            "标准答案：\n"
            "计算图由节点和边构成\n"
            "2、（5分）简述模型性能方法\n"
            "标准答案：\n"
            "数据增强与正则化\n"
        )
        items = parse_standard(text)
        assert [it["no"] for it in items] == [1, 2]
        assert items[0]["type"] == "essay"
        # 裸标题不误伤答案区分点：核心原因/改进方案不在题型词表
        text2 = "1. 计算图概念：节点与边\n标准答案：\n一、核心原因\n1. 严重过拟合\n二、改进方案\n1. 数据增强\n"
        items2 = parse_standard(text2)
        assert len(items2) == 1 and items2[0]["no"] == 1

    def test_inline_standard_answer_not_lost(self):
        """v2.21：同行答案（「标准答案：A」）提取，判分单元不整题丢失。"""
        from luna_agent.teaching.grader import _scan_units

        text = (
            "一、选择题（每题2分，共10分）\n"
            "1、（2分）下列哪个是过拟合的征兆？\n"
            "标准答案：A\n"
            "二、简答题（10分）\n"
            "2、（10分）什么是数据增强？\n"
            "标准答案：增加样本多样性\n"
        )
        units = _scan_units(text)
        # section 名沿用 _MAJOR_RE 截断行为：行内「括号+数字」处截断（（10分）→ 去掉）
        assert [(u["no"], u["score"], u["section"]) for u in units] == [
            (1, 2, "一、选择题（每题2分，共10分）"),
            (2, 10, "二、简答题"),
        ]
        assert units[0]["ans"] == ["A"]
        assert units[1]["ans"] == ["增加样本多样性"]

    def test_section_title_without_score(self):
        """v2.21：无分值大题标题（三、论述题）识别为新 section，答案区保护不受影响。"""
        from luna_agent.teaching.grader import _scan_units

        text = (
            "一、简答题（10分）\n"
            "1、（10分）什么是过拟合？\n"
            "标准答案：\n"
            "一、核心原因：模型过于复杂\n"
            "（1）训练误差低但测试误差高\n"
            "三、论述题\n"
            "2、（15分）如何缓解过拟合？\n"
            "标准答案：正则化、数据增强\n"
        )
        units = _scan_units(text)
        assert [(u["no"], u["section"]) for u in units] == [
            (1, "一、简答题"),
            (2, "三、论述题"),
        ]
        # 答案区分点（一、核心原因）仍在题1 答案中，未被误切为 section
        assert any("核心原因" in a for a in units[0]["ans"])
        assert units[1]["ans"] == ["正则化、数据增强"]
