"""语文字词工具测试 — 题库完整性 / 程序化出题不泄答案 / 程序化判题。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.teaching.chinese as chinese_mod  # noqa: E402
from luna_agent.teaching.chinese import chinese_quiz, chinese_verify  # noqa: E402
from luna_agent.teaching.tools import make_tools  # noqa: E402


class TestBankIntegrity:
    """受控题库数据完整性：答案必在选项中、id 唯一、kind 合法——题库是权威数据源。"""

    def test_bank_loads_and_has_items(self):
        bank = chinese_mod._load_chinese_bank()
        assert len(bank["items"]) >= 20

    def test_answer_always_in_options(self):
        for it in chinese_mod._load_chinese_bank()["items"]:
            assert it["answer"] in it["options"], f"{it['id']}: answer 不在选项中"

    def test_ids_unique(self):
        ids = [it["id"] for it in chinese_mod._load_chinese_bank()["items"]]
        assert len(ids) == len(set(ids))

    def test_kind_valid_and_options_four(self):
        for it in chinese_mod._load_chinese_bank()["items"]:
            assert it["kind"] in ("polyphone", "lookalike", "idiom"), it["id"]
            assert len(it["options"]) == 4, it["id"]
            assert it["explanation"].strip(), it["id"]


class TestChineseQuiz:
    def test_quiz_returns_question_without_answer(self):
        out = chinese_quiz({"kind": "polyphone", "count": 1})
        assert "[题目 poly-" in out
        assert "[选项]" in out
        assert "[标准答案]" not in out  # 答案绝不出现在出题阶段

    def test_quiz_kind_filter(self):
        out = chinese_quiz({"kind": "idiom", "count": 3})
        assert out.count("[题目 idiom-") == 3

    def test_quiz_invalid_kind_message(self):
        out = chinese_quiz({"kind": "physics"})
        assert "没有该类型" in out


class TestChineseVerify:
    def test_verify_correct_by_option_text(self):
        out = chinese_verify({"id": "poly-001", "answer": "jiàng"})
        assert "[判定] 正确" in out
        assert "[解析]" in out

    def test_verify_wrong_by_option_text(self):
        out = chinese_verify({"id": "poly-001", "answer": "qiáng"})
        assert "[判定] 错误" in out

    def test_verify_by_letter(self):
        # poly-001 options: [qiáng, qiǎng, jiàng, qiáng 和 jiàng 都对] → C = jiàng
        out = chinese_verify({"id": "poly-001", "answer": "C"})
        assert "[判定] 正确" in out

    def test_verify_unknown_id(self):
        out = chinese_verify({"id": "nope-999", "answer": "x"})
        assert "未找到题目" in out

    def test_verify_unrecognizable_answer(self):
        out = chinese_verify({"id": "poly-001", "answer": "随便写的"})
        assert "无法识别" in out

    def test_verify_missing_args(self):
        assert "缺少 id" in chinese_verify({"answer": "A"})
        assert "缺少 answer" in chinese_verify({"id": "poly-001"})


class TestToolRegistration:
    def test_tools_registered_and_readonly(self, tmp_path):
        tools = make_tools(str(tmp_path))
        by_name = {t.name: t for t in tools}
        assert "chinese_quiz" in by_name
        assert "chinese_verify" in by_name
        assert by_name["chinese_quiz"].readonly is True
        assert by_name["chinese_verify"].readonly is True
