"""主观题 AI 判分测试 — 分批/解析/重试/降级/占位（v2.19）。"""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.ai_grading import (  # noqa: E402
    is_placeholder,
    grade_essay_batch,
    parse_scores,
)

ITEMS = [
    {"no": 1, "type": "essay", "score": 5, "answers": ["计算图概念：节点与边；动态图优势：调试便捷；静态图用 tf.function"]},
    {"no": 2, "type": "code", "score": 50, "answers": ["参考代码：import tensorflow as tf"]},
]

STUDENTS = [
    {"name": "张三", "answers": {1: "计算图由节点和边构成，动态图调试方便。", 2: "import tensorflow as tf\nprint(tf.__version__)"}},
    {"name": "李四", "answers": {1: "不知道。", 2: ""}},
]


class TestParseScores:
    def test_parse_lines(self):
        text = "1|张三|4|要点基本齐全\n2|张三|45|实现等价\n1|李四|1|偏离要点\n2|李四|0|未作答\n"
        scores = parse_scores(text)
        assert scores == [(1, "张三", 4, "要点基本齐全"), (2, "张三", 45, "实现等价"),
                          (1, "李四", 1, "偏离要点"), (2, "李四", 0, "未作答")]

    def test_ignore_garbage(self):
        assert parse_scores("评分说明……\n题号|学生|得分\n1|张三|3|ok\n杂项\n") == [(1, "张三", 3, "ok")]


class TestGradeEssayBatch:
    def _llm(self, text: str):
        llm = Mock()
        llm.chat = Mock(return_value=text)
        return llm

    def test_full_flow_with_cap_and_fill(self):
        text = "1|张三|6|超出满分\n2|张三|50|实现等价\n1|李四|1|偏离\n"
        result = grade_essay_batch(self._llm(text), ITEMS, STUDENTS, batch_size=10)
        # 满分钳制：题1 满分 5，给 6 → 5
        assert result["张三"][1] == {"score": 5, "reason": "超出满分", "graded": True}
        assert result["张三"][2]["score"] == 50
        assert result["李四"][1]["score"] == 1
        # 李四题2 缺失 → 补漏待人工
        assert result["李四"][2]["graded"] is False

    def test_retry_then_success(self):
        llm = Mock()
        llm.chat = Mock(side_effect=[RuntimeError("boom"), "1|张三|3|ok\n2|张三|40|ok\n1|李四|0|空\n2|李四|0|空\n"])
        result = grade_essay_batch(llm, ITEMS, STUDENTS, batch_size=10)
        assert llm.chat.call_count == 2
        assert result["张三"][1]["score"] == 3

    def test_downgrade_after_two_failures(self):
        llm = Mock()
        llm.chat = Mock(side_effect=RuntimeError("down"))
        result = grade_essay_batch(llm, ITEMS, STUDENTS, batch_size=10)
        for name in ("张三", "李四"):
            for no in (1, 2):
                assert result[name][no]["graded"] is False
                assert "待人工" in result[name][no]["reason"]

    def test_batching(self):
        many = [{"name": f"学生{i}", "answers": {1: "答", 2: "码"}} for i in range(25)]
        lines = "\n".join(f"{no}|学生{i}|{score}|ok" for i in range(25) for no, score in ((1, 3), (2, 40)))
        llm = self._llm(lines)
        grade_essay_batch(llm, ITEMS, many, batch_size=10)
        assert llm.chat.call_count == 3  # 25 人 / 10 人一批 → 3 批

    def test_placeholder_marks_manual(self):
        llm = self._llm("1|张三|5|ok\n2|张三|50|ok\n1|李四|5|ok\n2|李四|50|ok\n")
        result = grade_essay_batch(llm, ITEMS, STUDENTS, batch_size=10)
        # 李四题2 作答为空（占位）→ 覆盖为待人工
        assert result["李四"][2]["graded"] is False
        assert "截图" in result["李四"][2]["reason"]


class TestIsPlaceholder:
    def test_blank_and_brackets(self):
        assert is_placeholder("") is True
        assert is_placeholder("（1）\n（2）\n（3）") is True
        assert is_placeholder(" ") is True

    def test_real_content(self):
        assert is_placeholder("计算图由节点和边构成。") is False
        assert is_placeholder("1. 2. 3.") is True
