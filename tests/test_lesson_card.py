"""`scripts/lesson_card.py`（备课卡 → 链路 YAML）的行为测试。

为什么要有这个测试
------------------
这个脚本的全部价值就是**三条硬规则由构造保证**，而这三条各自有实测血案：

  · `quiz` 步不绑 `tool:ask_user` → 模型说句话就算完成，**整课零提问**
  · `tool:` 完成步不写 `on_fail`  → 模型不配合时**整课提前终止**
  · 备课步用默认 `text` 完成       → 模型"先问学生"的空转（**加 prompt 无效**）

所以这里不测"能跑"，测三件事：
  1. **硬规则**：任何卡片生成的链路都必须满足三条（含 3 题展开、加实跑步等分支）
  2. **解析契约**：老师的例子（`>`）与提示（`*`）不得混进内容；必填缺失/不合法要报错而不是猜
  3. **渲染可回读**：手写缩进的 YAML 必须能被 `yaml.safe_load` + `parse_chain` 吃下
     （手写缩进最容易出的错就是"看起来对、解析不了"）
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "lesson_card.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("lesson_card", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


lc = _load_module()


# ---------------------------------------------------------------------------
# 卡片构造助手（严格按 docs/老师备课卡.md 的契约：`>` 例子、`*` 提示、`（` 占位）
# ---------------------------------------------------------------------------

def _quiz_section(no: int, answer: str = "B") -> str:
    return (
        "## ★ 考一道选择题\n"
        "\n"
        "```\n"
        f"题干：第 {no} 题，哪个选项对？\n"
        "A. 甲说法\n"
        "B. 乙说法\n"
        "C. 丙说法\n"
        "D. 丁说法\n"
        f"正确答案：{answer}\n"
        "学生最可能怎么错：把甲说法当成了标准答案\n"
        "```\n"
    )


def _card(*, name="分数为什么不能直接相加", points=None, closing="分母不同先通分。",
          questions=1, source="", run="", delay="", material=""):
    pts = points if points is not None else [
        "分母不同，份的大小就不一样，不能直接相加",
        "必须先通分：把两块都切成同样大的份",
        "通分只改份的大小，不改总数的多少",
    ]
    pblock = "\n".join(f"{i}. {p}" for i, p in enumerate(pts, 1))
    qblock = "".join(_quiz_section(i, answer="B") for i in range(1, questions + 1))
    return (
        "# 一节课的备课卡\n"
        "\n"
        "*这是提示行，解析器必须忽略。*\n"
        "\n"
        "## ★ 课名\n"
        "\n"
        "（在这里写课名）\n"
        "\n"
        f"{name}\n"
        "\n"
        "> 例：二分查找的边界为什么不会死循环\n"
        "\n"
        "## ★ 必讲要点\n"
        "\n"
        "*3–5 条，一件占一行。*\n"
        "\n"
        f"{pblock}\n"
        "4.（想加才写）\n"
        "5.（想加才写）\n"
        "\n"
        "> 例（解析器必须忽略这些）：\n"
        "> 1. 这是例子里的一条，不该出现在结果里\n"
        "\n"
        "## ★ 必须记住的一句话\n"
        "\n"
        "（在这里写）\n"
        "\n"
        f"{closing}\n"
        "\n"
        f"{qblock}"
        "\n"
        "## 想加就写（不写就用默认）\n"
        "\n"
        f"先查资料：{source}\n"
        f"先跑一遍：{run}\n"
        f"讲完停几秒：{delay}\n"
        f"学生手上的项目或教材：{material}\n"
        "\n"
        "> 例（这些也都要忽略）：\n"
        "> 先查资料：教材第三章\n"
        "> 先跑一遍：要\n"
        "> 讲完停几秒：20\n"
    )


def _steps(chain: dict) -> list[dict]:
    return chain["steps"]


def _kinds(chain: dict) -> list[str]:
    return [s["step"] for s in _steps(chain)]


def _errors(chain: dict) -> list[str]:
    return lc.self_check(chain)


# ---------------------------------------------------------------------------
# 一、解析契约
# ---------------------------------------------------------------------------

class TestParseContract:

    def test_examples_and_hints_are_ignored(self):
        card = lc.parse_card(_card())
        assert card["name"] == "分数为什么不能直接相加"
        assert card["points"] == [
            "分母不同，份的大小就不一样，不能直接相加",
            "必须先通分：把两块都切成同样大的份",
            "通分只改份的大小，不改总数的多少",
        ], "`>` 里的例子或 `（想加才写）` 占位混进要点了"
        assert card["closing"] == "分母不同先通分。"

    def test_blank_option_lines_do_not_eat_the_next_line(self):
        """回归 2026-09-14 实测 bug：`\\s*` 吃换行，空值行会把下一行当值。

        症状：`先跑一遍：`（留空＝用默认）被读成「讲完停几秒：20」→ 凭空多出实跑步。
        留空是最常见的情况，所以这条必须锁死。
        """
        card = lc.parse_card(_card())
        assert card["source"] == ""
        assert card["want_run"] is False, "留空被误判成「要跑」"
        assert card["delay_s"] == lc.DEFAULT_DELAY_S
        assert card["material"] == ""

    def test_optional_values_are_read_when_filled(self):
        card = lc.parse_card(_card(source="教材第三章", run="要", delay="20 秒",
                                   material="一个猜数字小游戏"))
        assert card["source"] == "教材第三章"
        assert card["want_run"] is True
        assert card["delay_s"] == 20
        assert card["material"] == "一个猜数字小游戏"

    def test_parenthesised_placeholder_is_treated_as_blank(self):
        """卡片原样的「（…）说明」不算填过，应回落到默认。"""
        card = lc.parse_card(_card(delay="（写数字；不写＝15）"))
        assert card["delay_s"] == lc.DEFAULT_DELAY_S

    def test_placeholder_fill_token_means_default(self):
        card = lc.parse_card(_card(run="（想加才写）"))
        assert card["want_run"] is False

    @pytest.mark.parametrize("make, needle", [
        (lambda: _card(points=[]), "至少 3 条"),
        (lambda: _card(points=["只有一条"]), "至少 3 条"),
        (lambda: _card(points=["a", "b", "c", "d", "e", "f"]), "最多 5 条"),
        (lambda: _card(questions=4), "最多 3 道"),
        (lambda: _card(delay="随便停一会儿"), "没找到数字"),
        (lambda: _card(closing=""), "必须记住的一句话"),
    ])
    def test_bad_cards_raise_with_actionable_message(self, make, needle):
        with pytest.raises(lc.CardError) as e:
            lc.parse_card(make())
        assert needle in str(e.value), f"报错信息没说清怎么改：{e.value}"

    def test_bad_answer_letter_raises(self):
        card_text = _card().replace("正确答案：B", "正确答案：B 和 C 都对")
        with pytest.raises(lc.CardError) as e:
            lc.parse_card(card_text)
        assert "正确答案" in str(e.value)

    def test_missing_option_raises(self):
        card_text = _card().replace("C. 丙说法\n", "")
        with pytest.raises(lc.CardError) as e:
            lc.parse_card(card_text)
        assert "选项 C" in str(e.value)


# ---------------------------------------------------------------------------
# 二、三条硬规则（本脚本存在的全部理由）
# ---------------------------------------------------------------------------

class TestHardRules:

    def test_minimal_card_satisfies_all_three(self):
        chain = lc.build_chain(lc.parse_card(_card()), "demo")
        assert _errors(chain) == []
        first = _steps(chain)[0]
        assert first["step"] == "decompose"
        assert first["complete_on"].startswith("tool:"), "备课步必须绑 tool 信号（防空转）"
        for s in _steps(chain):
            if s["step"] == "quiz":
                assert s["complete_on"] == "tool:ask_user", "quiz 步必须绑 ask_user"
            if str(s.get("complete_on", "")).startswith("tool:"):
                assert s.get("on_fail"), f"{s['id']} 是 tool 完成步却没 on_fail"

    def test_hard_rules_hold_with_run_step(self):
        chain = lc.build_chain(lc.parse_card(_card(run="要")), "demo")
        assert _errors(chain) == []
        assert "run" in _kinds(chain)

    def test_hard_rules_hold_with_project_source(self):
        chain = lc.build_chain(lc.parse_card(_card(source="项目里的 engine 目录")), "demo")
        assert _errors(chain) == []
        first = _steps(chain)[0]
        assert first["complete_on"] == "tool:read"
        assert "rag_search" not in first["tools"]

    def test_hard_rules_hold_with_three_questions(self):
        chain = lc.build_chain(lc.parse_card(_card(questions=3)), "demo")
        assert _errors(chain) == []
        assert _kinds(chain).count("quiz") == 3

    def test_self_check_catches_a_broken_chain(self):
        """反证：把钩子拿掉，self_check 必须点出来（否则它是空转的）。"""
        chain = lc.build_chain(lc.parse_card(_card()), "demo")
        quiz = next(s for s in _steps(chain) if s["step"] == "quiz")
        quiz.pop("on_fail")
        assert any("on_fail" in p for p in lc.self_check(chain))

        chain2 = lc.build_chain(lc.parse_card(_card()), "demo")
        quiz2 = next(s for s in _steps(chain2) if s["step"] == "quiz")
        quiz2["complete_on"] = "text"
        assert any("quiz" in p for p in lc.self_check(chain2))


# ---------------------------------------------------------------------------
# 三、结构：步序与迁移
# ---------------------------------------------------------------------------

class TestStructure:

    def test_single_question_step_sequence(self):
        chain = lc.build_chain(lc.parse_card(_card()), "demo")
        assert _kinds(chain) == ["decompose", "explain", "quiz", "review", "review"]
        assert chain["entry"] == "s1"
        assert [_s["id"] for _s in _steps(chain)] == ["s1", "s2", "s3", "s4", "s5"]
        assert _steps(chain)[-1].get("exit") is True

    def test_run_step_sits_between_plan_and_explain(self):
        chain = lc.build_chain(lc.parse_card(_card(run="要")), "demo")
        assert _kinds(chain) == ["decompose", "run", "explain", "quiz", "review", "review"]
        assert _steps(chain)[1]["complete_on"] == "tool:run"

    def test_transitions_skip_run_when_planning_fails(self):
        chain = lc.build_chain(lc.parse_card(_card(run="要")), "demo")
        s1, s2 = _steps(chain)[0], _steps(chain)[1]
        assert s1["next"] == s2["id"] and s1["on_fail"] == "s3", "备课失败应直落讲授"

    def test_three_questions_chain_correctly(self):
        chain = lc.build_chain(lc.parse_card(_card(questions=3)), "demo")
        ids = [s["id"] for s in _steps(chain)]
        quizzes = [s for s in _steps(chain) if s["step"] == "quiz"]
        assert len(ids) == 9, f"3 题应为 备课+讲授+3×(考察+补救)+收尾 = 9 步，实际 {len(ids)}"
        closing = ids[-1]
        for i, q in enumerate(quizzes):
            expected = quizzes[i + 1]["id"] if i + 1 < len(quizzes) else closing
            assert q["on_outcome"]["correct"] == expected, "答对没有指向下一题/收尾"
            assert q["on_outcome"]["wrong"] == q["on_fail"] == q["on_timeout"], \
                "答错/超时/不配合应都进本题补救"
        # 补救步一律往下走，不会回头重考
        for s in _steps(chain):
            if s["step"] == "review" and not s.get("exit"):
                assert s.get("next")

    def test_delay_default_and_override(self):
        assert _steps(lc.build_chain(lc.parse_card(_card()), "d"))[1]["delay_s"] == 15
        assert _steps(lc.build_chain(lc.parse_card(_card(delay="20")), "d"))[1]["delay_s"] == 20


# ---------------------------------------------------------------------------
# 四、渲染与 CLI
# ---------------------------------------------------------------------------

class TestRenderAndCli:

    def test_rendered_yaml_roundtrips(self, tmp_path):
        """手写缩进的 YAML 必须能被 yaml + parse_chain 吃下。"""
        chain = lc.build_chain(lc.parse_card(_card(questions=2, run="要")), "roundtrip")
        text = lc.render_yaml(chain)
        data = yaml.safe_load(text)
        assert data["id"] == "roundtrip" and len(data["steps"]) == 8
        # 再走一遍仓库自己的解析器
        from luna_agent.engine.orchestration import parse_chain
        parsed = parse_chain(data)
        assert parsed.entry == "s1" and len(parsed.steps) == 8

    def test_name_with_yaml_metachars_renders_and_reads_back(self):
        """回归 2026-09-14：课名里一个半角冒号就能让文件解析不了。

        `name:` 原是裸标量，`二分查找: 边界` 被 YAML 当作嵌套映射直接报错；而 self_check
        校的是 dict（合法），于是脚本照旧打印「已自检通过」并落盘。
        """
        chain = lc.build_chain(lc.parse_card(_card(name="二分查找: 边界")), "meta")
        text = lc.render_yaml(chain)
        assert lc.verify_yaml_text(text) == []
        assert yaml.safe_load(text)["name"] == "二分查找: 边界"

    def test_render_verification_is_not_a_noop(self):
        """反证：两层都要能点出问题，否则新加的这次自检是空转的。"""
        assert lc.verify_yaml_text("name: 二分查找: 边界\n"), "裸标量出错时应当报"
        assert lc.verify_yaml_text("name: 只有名字\n"), "合法 YAML 但 parse_chain 拒时也应当报"

    def test_render_does_not_consume_internal_key_twice(self):
        """render_yaml 会弹掉 `_card`，重复调用不得 AttributeError。"""
        chain = lc.build_chain(lc.parse_card(_card()), "twice")
        a = lc.render_yaml(chain)
        b = lc.render_yaml(chain)
        assert a == b

    def test_cli_print_does_not_write(self, tmp_path, capsys):
        card = tmp_path / "card.md"
        card.write_text(_card(), encoding="utf-8")
        out = tmp_path / "chains"
        rc = lc.main([str(card), "--id", "demo", "--out", str(out), "--print"])
        assert rc == 0
        assert "id: demo" in capsys.readouterr().out
        assert not out.exists(), "--print 不该落盘"

    def test_cli_writes_and_refuses_overwrite(self, tmp_path, capsys):
        card = tmp_path / "card.md"
        card.write_text(_card(), encoding="utf-8")
        out = tmp_path / "chains"
        assert lc.main([str(card), "--id", "demo", "--out", str(out)]) == 0
        dest = out / "demo.yaml"
        assert dest.is_file()
        capsys.readouterr()
        assert lc.main([str(card), "--id", "demo", "--out", str(out)]) == 1, "已存在时应拒绝"
        assert "--force" in capsys.readouterr().err
        assert lc.main([str(card), "--id", "demo", "--out", str(out), "--force"]) == 0

    def test_cli_refuses_when_rendered_text_is_broken(self, tmp_path, capsys, monkeypatch):
        """把渲染器换成坏的，CLI 必须在**落盘前**拦住 —— 证明这层自检真的接上了。"""
        card = tmp_path / "card.md"
        card.write_text(_card(), encoding="utf-8")
        out = tmp_path / "chains"
        monkeypatch.setattr(lc, "render_yaml", lambda chain: "name: 二分查找: 边界\nsteps: []\n")
        assert lc.main([str(card), "--id", "demo", "--out", str(out)]) == 1
        assert "回读不过" in capsys.readouterr().err
        assert not out.exists(), "自检没过就不该落盘"

    def test_cli_rejects_bad_id(self, tmp_path, capsys):
        card = tmp_path / "card.md"
        card.write_text(_card(), encoding="utf-8")
        assert lc.main([str(card), "--id", "我的课", "--print"]) == 1
        assert "不合法" in capsys.readouterr().err

    def test_cli_reports_card_error_without_traceback(self, tmp_path, capsys):
        card = tmp_path / "card.md"
        card.write_text(_card(points=["只有一条"]), encoding="utf-8")
        assert lc.main([str(card), "--id", "demo", "--print"]) == 1
        err = capsys.readouterr().err
        assert "备课卡不合规" in err and "至少 3 条" in err


# ---------------------------------------------------------------------------
# 五、文档不漂移：仓库里那份示例卡必须真的能编译
# ---------------------------------------------------------------------------

class TestExampleCardStaysCompilable:

    def test_repo_example_card_compiles(self):
        """`docs/老师备课卡-示例.md` 是给老师看的"填好的样子"。

        它一旦和解析契约脱节，老师照它填就会被拒 —— 所以把它当契约测试跑。
        """
        path = REPO_ROOT / "docs" / "老师备课卡-示例.md"
        if not path.is_file():
            pytest.skip("docs/ 不在本次检出中（.gitignore）")
        chain = lc.build_chain(lc.parse_card(path.read_text(encoding="utf-8")),
                               "binary-search-boundary")
        assert lc.self_check(chain) == []
        assert _steps(chain)[-1].get("exit") is True
