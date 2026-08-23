"""语文字词工具测试 — 题库完整性 / 程序化出题不泄答案 / 程序化判题。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.teaching.chinese as chinese_mod  # noqa: E402
from luna_agent.teaching.chinese import chinese_quiz, chinese_verify, mask_lookalike_question  # noqa: E402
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


class TestLookalikeMask:
    """v2.26：lookalike 泄底题干挖空——答案字不再出现在题干里；占位符单字符 □ 数位无歧义。"""

    def test_first_char_masked(self):
        assert mask_lookalike_question("「川流不息」中第一个字怎么写？", "川") == "「□流不息」中应填哪个字？"

    def test_second_char_masked(self):
        assert mask_lookalike_question("「按部就班」中第二个字怎么写？", "部") == "「按□就班」中应填哪个字？"

    def test_last_char_masked(self):
        assert mask_lookalike_question("「一诺千金」中最后一个字怎么写？", "金") == "「一诺千□」中应填哪个字？"

    def test_look006_position_consistency(self):
        """用户反馈核查：look-006 挖空后空位在单字符第 3 位（与答案「及」一致），无双字符数位歧义。"""
        masked = mask_lookalike_question("「迫不及待」中第三个字怎么写？", "及")
        assert masked == "「迫不□待」中应填哪个字？"
        # □ 是单字符：迫1 不2 □3 待4 —— 空位唯一对应第 3 位
        assert len("迫不□待") == 4
        assert "迫不□待".index("□") == 2

    def test_choice_style_untouched(self):
        # 选择式（写法正确）不匹配泄底正则 → 原样
        assert mask_lookalike_question("下列哪个词写法正确？", "辨别") == "下列哪个词写法正确？"

    def test_position_mismatch_untouched(self):
        # 答案字不在题干预期位置（数据不一致）→ 不强行挖空
        assert mask_lookalike_question("「川流不息」中第一个字怎么写？", "息") == "「川流不息」中第一个字怎么写？"

    def test_quiz_render_masks_lookalike(self):
        """chinese_quiz 渲染的 lookalike 题题干不再含答案字（抽查全部泄底题）。"""
        import json
        from pathlib import Path

        bank = json.loads((Path(__file__).resolve().parent.parent / "data" / "chinese_words.json").read_text(encoding="utf-8"))
        leaky = [it for it in bank["items"] if it.get("kind") == "lookalike" and ("字怎么写" in it.get("question", ""))]
        assert leaky, "题库中应有泄底类 lookalike 题"
        for it in leaky:
            masked = mask_lookalike_question(it["question"], it["answer"])
            # 题干中不再包含答案字（挖空后答案字被□替代）
            assert it["answer"] not in masked, f"{it['id']} 泄底未修复: {masked}"
            assert "□" in masked, f"{it['id']} 未挖空: {masked}"
            # 措辞统一为纯挖空式（不再保留「第N个字怎么写」双信息）
            assert masked.endswith("中应填哪个字？"), f"{it['id']} 措辞未统一: {masked}"


class TestToolRegistration:
    def test_tools_registered_and_readonly(self, tmp_path):
        tools = make_tools(str(tmp_path))
        by_name = {t.name: t for t in tools}
        assert "chinese_quiz" in by_name
        assert "chinese_verify" in by_name
        assert by_name["chinese_quiz"].readonly is True
        assert by_name["chinese_verify"].readonly is True
