"""英语规则变换出题测试 —— 用独立声明的词形表交叉校验规则推导。

生产代码用「规则」推导词形（+s/+es/y→ies/+ed/…），本文件用**独立写死的期望表**
逐词校验。两边不一致即失败 —— 这比"跑一遍不报错"强，因为它能抓到
run→running / listen→listening 这类**规则本身写错**（重读闭音节双写无法从拼写推出，
是本模块最容易写错的一处）。

另锁三件事：
1. 题面必须是**正确英语**：动词的登记补语必须出现在题面里
   （首版曾产出 The girl wants to school / My sister made with friends）。
2. 判题**无状态可重放**：id = eng-<rule>-<seed>，同 id 必得同题。
3. 干扰项是程序化的常见错形，不是随机词。
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.config import DEFAULT_CONFIG  # noqa: E402
from luna_agent.teaching.english import (  # noqa: E402
    IRREGULAR_PLURALS,
    IRREGULAR_VERB_PAST,
    RULE_BY_KNOWLEDGE_POINT,
    _BE_SENTENCES,
    _VERB_FRAMES,
    degrees_of,
    english_quiz_handler,
    english_quiz_programmatic,
    english_verify,
    make_item,
    parse_item_id,
    past_tense_of,
    plural_of,
    present_participle_of,
    third_person_of,
)

GRADES = DEFAULT_CONFIG["english"]["grades"]
SAMPLES = 60

# ═══════════════════════════════════════════════════════════════════════
# 独立期望表（刻意手写，不复用生产代码的规则）
# ═══════════════════════════════════════════════════════════════════════

# 期望词形表外置在 english-bench.json（scripts/english_bench.py 消费同一份）：
# 生产代码用**规则**推导词形，本表是**手写**的对照值 —— 两边独立，
# 才能抓到「规则本身写错」（run→running 与 listen→listening 只差重音）。
_BENCH = json.loads((Path(__file__).resolve().parent.parent / "english-bench.json").read_text(encoding="utf-8"))
_EXPECTED_VERB_FORMS: dict[str, tuple[str, ...]] = {k: tuple(v) for k, v in _BENCH["verbs"].items()}
_EXPECTED_PLURALS: dict[str, str] = _BENCH["plurals"]
_EXPECTED_DEGREES: dict[str, tuple[str, ...]] = {k: tuple(v) for k, v in _BENCH["degrees"].items()}
_BENCH_RULES: dict[str, dict] = _BENCH["rules"]


class TestTransformationRules:
    def test_every_verb_matches_independent_table(self):
        assert set(_EXPECTED_VERB_FORMS) == set(_VERB_FRAMES), (
            "期望表与生产动词池不一致："
            f"仅期望表有 {sorted(set(_EXPECTED_VERB_FORMS) - set(_VERB_FRAMES))}，"
            f"仅生产有 {sorted(set(_VERB_FRAMES) - set(_EXPECTED_VERB_FORMS))}"
        )
        for verb, (third, past, ing) in _EXPECTED_VERB_FORMS.items():
            assert third_person_of(verb) == third, verb
            assert past_tense_of(verb) == past, verb
            assert present_participle_of(verb) == ing, verb

    def test_doubling_is_explicit_not_guessed(self):
        """重读闭音节双写不能从拼写推出：run→running 但 listen→listening。"""
        assert present_participle_of("run") == "running"
        assert present_participle_of("listen") == "listening"
        assert present_participle_of("visit") == "visiting"
        assert past_tense_of("stop") == "stopped"
        assert past_tense_of("visit") == "visited"

    def test_every_noun_matches_independent_table(self):
        for noun, plural in _EXPECTED_PLURALS.items():
            assert plural_of(noun) == plural, noun

    def test_every_irregular_plural_is_covered_by_table(self):
        """不规则表全量过一遍（值不能被规则推导覆盖）。"""
        for noun, plural in IRREGULAR_PLURALS.items():
            assert plural_of(noun) == plural
            assert plural != noun + "s" or noun.endswith("s")

    def test_every_irregular_verb_past_is_used_by_rule(self):
        for verb, past in IRREGULAR_VERB_PAST.items():
            assert past_tense_of(verb) == past

    def test_every_adjective_matches_independent_table(self):
        for adjective, expected in _EXPECTED_DEGREES.items():
            assert degrees_of(adjective) == expected, adjective


class TestItemInvariants:
    def test_every_rule_yields_four_unique_options_with_answer_included(self):
        for rule in RULE_BY_KNOWLEDGE_POINT.values():
            for seed in range(SAMPLES):
                item = make_item(rule, seed)
                assert item["answer"] in item["options"], (rule, item)
                assert len(item["options"]) == 4, (rule, item)
                assert len(set(item["options"])) == 4, (rule, item)
                assert "___" in item["question"], (rule, item)

    def test_question_uses_the_registered_verb_frame(self):
        """题面必须使用该动词登记的补语 —— 首版曾产出 wants to school / made with friends。"""
        for rule in ("third_person", "can_modal", "past_tense", "will_future", "present_continuous"):
            for seed in range(SAMPLES):
                item = make_item(rule, seed)
                verb = item["question"].split("(")[1].split(")")[0]
                assert verb in _VERB_FRAMES, (rule, item)
                assert _VERB_FRAMES[verb] in item["question"], (rule, item)

    def test_be_sentences_agree_in_number(self):
        """主语与表语必须同数（否则 The boys ___ a student 自相矛盾）。

        唯一允许的例外是 You —— 它既可指单数也可指复数，句中用单数表语 "a student" 成立。
        """
        for subject, be, complement in _BE_SENTENCES:
            if complement.endswith("s"):  # 复数表语 → 必须用 are
                assert be == "are", (subject, be, complement)
            else:  # 单数表语 → 用 am/is，或主语的 You
                assert be in ("am", "is") or subject == "You", (subject, be, complement)
        for seed in range(SAMPLES):
            item = make_item("be_verb", seed)
            assert item["answer"] in item["options"]

    def test_plural_items_use_noun_agnostic_place(self):
        for seed in range(SAMPLES):
            assert "in the picture" in make_item("plural", seed)["question"]

    def test_distractors_are_error_forms_not_random_words(self):
        """三单题的错误项应来自「同词的其他形式 / 同表其他三单形 / 不规则三单」，
        不该出现与考点无关的随机词。"""
        from luna_agent.teaching.english import IRREGULAR_VERB_THIRD, _all_third_persons

        allowed = set(_all_third_persons()) | set(IRREGULAR_VERB_THIRD.values())
        allowed |= set(_VERB_FRAMES)
        allowed |= {present_participle_of(v) for v in _VERB_FRAMES}
        allowed |= {past_tense_of(v) for v in _VERB_FRAMES}
        for seed in range(SAMPLES):
            item = make_item("third_person", seed)
            for opt in item["options"]:
                assert opt in allowed, (item, opt)

    def test_explanation_states_the_answer(self):
        for rule in RULE_BY_KNOWLEDGE_POINT.values():
            for seed in range(10):
                item = make_item(rule, seed)
                assert item["answer"] in item["explanation"], (rule, item)


class TestDeterminismAndIdRoundTrip:
    def test_same_seed_same_item(self):
        assert make_item("past_tense", 12345) == make_item("past_tense", 12345)

    def test_different_seed_differs(self):
        a = [make_item("past_tense", s)["question"] for s in range(40)]
        assert len(set(a)) > 1

    def test_id_round_trip(self):
        item = make_item("present_continuous", 777)
        assert parse_item_id(item["id"]) == ("present_continuous", 777)
        assert item["id"] == "eng-present_continuous-777"

    @pytest.mark.parametrize("bad", ["bogus", "eng-x", "eng-past_tense-", "eng-past_tense-abc", "ENG-x-1"])
    def test_bad_ids_rejected(self, bad):
        assert parse_item_id(bad) is None
        assert "无法识别题目 id" in english_verify({"id": bad, "answer": "x"})

    def test_empty_id_reports_missing_param(self):
        assert parse_item_id("") is None
        assert "缺少 id" in english_verify({"id": "", "answer": "x"})

    def test_unknown_rule_raises(self):
        with pytest.raises(ValueError):
            make_item("no_such_rule", 1)


class TestEnglishVerify:
    def test_correct_answer_text(self):
        item = make_item("past_tense", 42)
        out = english_verify({"id": item["id"], "answer": item["answer"]})
        assert "[判定] 正确" in out
        assert item["answer"] in out

    def test_wrong_answer_text(self):
        item = make_item("past_tense", 42)
        wrong = next(o for o in item["options"] if o != item["answer"])
        out = english_verify({"id": item["id"], "answer": wrong})
        assert "[判定] 错误" in out
        assert "[标准答案]" in out

    def test_answer_as_letter(self):
        item = make_item("past_tense", 42)
        letter = "ABCD"[item["options"].index(item["answer"])]
        assert "[判定] 正确" in english_verify({"id": item["id"], "answer": letter})

    def test_missing_params(self):
        assert "缺少 id" in english_verify({"answer": "x"})
        assert "缺少 answer" in english_verify({"id": "eng-past_tense-1"})

    def test_unrecognised_answer_text(self):
        item = make_item("past_tense", 42)
        assert "无法识别学生答案" in english_verify({"id": item["id"], "answer": "zzz"})

    def test_wrong_path_tells_agent_to_sediment(self):
        item = make_item("past_tense", 42)
        wrong = next(o for o in item["options"] if o != item["answer"])
        assert "memory_save" in english_verify({"id": item["id"], "answer": wrong})


class TestQuizHandlerRouting:
    def test_every_config_knowledge_point_gets_programmatic_items(self):
        """config.yaml 四个年级的每个语法知识点都应落在规则表内（否则真值覆盖不全）。"""
        for grade_s, entry in GRADES.items():
            for kp in entry["grammar"]:
                assert kp in RULE_BY_KNOWLEDGE_POINT, f"grade {grade_s} 的知识点缺规则: {kp}"

    def test_bench_spec_matches_config(self):
        """english-bench.json 里声明的 (年级, 知识点) 必须与 config 一致 —— 防文档与配置漂移。"""
        assert _BENCH_RULES, "english-bench.json 缺少 rules 段"
        for rule, spec in _BENCH_RULES.items():
            assert RULE_BY_KNOWLEDGE_POINT[spec["knowledge_point"]] == rule, rule
            entry = GRADES.get(str(spec["grade"])) or {}
            assert spec["knowledge_point"] in entry["grammar"], (rule, spec)

    def test_handler_returns_programmatic_items(self):
        out = english_quiz_handler(GRADES, {"grade": 6, "knowledge_points": ["现在进行时"], "count": 3})
        assert out.startswith("[english-quiz]")
        assert "程序化出题" in out
        assert out.count("[题目 eng-") == 3
        assert "english_verify" in out  # 判题指令
        assert "travel" in english_quiz_handler(GRADES, {"grade": 5, "knowledge_points": ["一般过去时"]})

    def test_items_are_verifiable_end_to_end(self):
        """闭环比对：从工具输出的题干/选项里拿到的答案，必须能被 english_verify 判对。"""
        out = english_quiz_handler(GRADES, {"grade": 5, "knowledge_points": ["一般过去时"], "count": 4})
        ids = [line.split()[1] for line in out.splitlines() if line.startswith("[题目 eng-")]
        assert len(ids) == 4
        for item_id in ids:
            rule, seed = parse_item_id(item_id)
            item = make_item(rule, seed)
            assert f"[选项] " + " / ".join(item["options"]) in out
            assert "[判定] 正确" in english_verify({"id": item_id, "answer": item["answer"]})

    def test_reading_comprehension_falls_back_to_baseline(self):
        """阅读题无法程序化 → 回落基准块，且必须让人看出这是模型生成（无程序真值）。"""
        out = english_quiz_handler(
            GRADES, {"grade": 5, "knowledge_points": ["一般过去时"], "question_type": "reading_comprehension"}
        )
        assert out.startswith("[english-quiz]")
        assert "程序化出题" not in out
        assert "纯 JSON" in out
        assert "travel" in out  # 5 年级词汇基准

    def test_unknown_knowledge_point_falls_back(self):
        grades = {"6": {"vocab": ["a"], "grammar": ["自定义语法"]}}
        out = english_quiz_handler(grades, {"grade": 6, "knowledge_points": ["自定义语法"]})
        assert "程序化出题" not in out
        assert "纯 JSON" in out

    def test_validation_still_precedes_generation(self):
        assert "参数校验未通过" in english_quiz_handler(
            GRADES, {"grade": 3, "knowledge_points": ["现在进行时"]}
        )
        assert "参数校验未通过" in english_quiz_handler(GRADES, {"grade": 7, "knowledge_points": ["一般现在时"]})

    def test_count_clamped(self):
        out = english_quiz_handler(GRADES, {"grade": 6, "knowledge_points": ["比较级最高级"], "count": 99})
        assert out.count("[题目 eng-") == 10

    def test_multi_knowledge_points_cycle(self):
        out = english_quiz_handler(
            GRADES, {"grade": 6, "knowledge_points": ["现在进行时", "比较级最高级"], "count": 4}
        )
        assert out.count("现在进行时") >= 2
        assert out.count("比较级最高级") >= 2

    def test_programmatic_helper_returns_none_outside_rules(self):
        assert english_quiz_programmatic(GRADES, 6, "人教版", "single_choice", 2, ["不存在的点"]) is None
        assert english_quiz_programmatic(GRADES, 6, "人教版", "reading_comprehension", 2, ["现在进行时"]) is None


class TestToolRegistration:
    def test_tools_registered_readonly(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        tools = {t.name: t for t in make_tools(str(tmp_path), english_grades=GRADES)}
        for name in ("english_quiz", "english_verify"):
            assert name in tools, name
            assert tools[name].readonly is True
        assert "id" in tools["english_verify"].parameters
        assert "answer" in tools["english_verify"].parameters

    def test_agent_can_verify_through_tool_map(self, tmp_path, monkeypatch):
        import luna_agent.teaching.agent as agent_mod

        monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))
        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        from luna_agent.teaching.agent import TeachingAgent

        agent = TeachingAgent(
            project_root=str(tmp_path / "proj"), config_path=str(tmp_path / "nonexistent.yaml"), fresh=True
        )
        out = agent.tool_map["english_quiz"].handler({"grade": 6, "knowledge_points": ["比较级最高级"], "count": 1})
        item_id = next(line.split()[1] for line in out.splitlines() if line.startswith("[题目 eng-"))
        rule, seed = parse_item_id(item_id)
        item = make_item(rule, seed)
        verdict = agent.tool_map["english_verify"].handler({"id": item_id, "answer": item["answer"]})
        assert "正确" in verdict
