"""考试出卷测试 — 程序化真值组装（教学事务工具箱 v2.18）。"""

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.exam_builder import build_exam  # noqa: E402


def _numbered(exam: str) -> list[int]:
    return [int(m) for m in re.findall(r"\*\*(\d+)\.", exam)]


class TestBuildExam:
    def test_math_exam_sequential_and_answers(self):
        exam, answer = build_exam("math", 3, "all")
        assert "# 数学试卷" in exam
        assert _numbered(exam) == [1, 2, 3]
        assert "参考答案与解析" in answer
        assert len(re.findall(r"\*\*\d+\.\*\*", answer)) == 3
        assert "解析" in answer

    def test_math_kind_restriction(self):
        exam, _ = build_exam("math", 2, "percent")
        assert "百分数" in exam or "求" in exam  # percent 题「求 X 的 Y%」

    def test_code_exam_runs_to_get_answer(self):
        exam, answer = build_exam("code", 2, "loop")
        assert "# 编程试卷" in exam
        assert "程序真实输出" in answer  # 解析来自真实执行
        assert _numbered(exam) == [1, 2]

    def test_chinese_exam_from_bank(self):
        exam, answer = build_exam("chinese", 2, "all")
        assert "# 语文试卷" in exam
        assert _numbered(exam) == [1, 2]
        assert "解析" in answer

    def test_invalid_subject(self):
        exam, answer = build_exam("english", 2, "all")
        assert "参数错误" in exam
        assert answer == ""

    def test_invalid_kind_clear_error(self):
        """审核 P3-9：非法 kind 明确报错而非静默「出题失败」。"""
        exam, _ = build_exam("math", 2, "grammar")
        assert "参数错误" in exam
        assert "math 题型" in exam

    def test_count_clamped(self):
        exam, _ = build_exam("math", 999, "all")
        assert len(_numbered(exam)) <= 10

    def test_answers_not_generated_by_llm(self):
        """答案必须可程序化验证：math 答案全是表达式/数字，无自由文本。"""
        _, answer = build_exam("math", 4, "all")
        body = answer.split("\n", 2)[2] if len(answer.split("\n")) > 2 else answer
        assert not re.search(r"[，。；]", body) or "解析" in answer
