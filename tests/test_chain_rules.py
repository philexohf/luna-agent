"""教学链路「教学规则」校验（2026-09-14）。

为什么要有它
------------
`parse_chain` 只校验**结构**；教学规则原先只活在 `tests/test_chain_templates.py` 里，
而那个测试**只扫内置 `chains/`**——用户从管理后台导入的 `data/chains/*.yaml`
一条都不过。实测缺口（2026-09-14）：作者 2026-08-18 手写的
`data/chains/project-computer-vision.yaml` 违反 R3，**导入预览却全放行**。

本文件守三件事：
  1. `validate_chain` 的四条规则各自真的会翻红（逐条构造违规链）；
  2. 真实文件的口径稳定（内置 5 模板 + 生成的演示链必须 0 条；上面那份用户链恰 R3 一条）；
  3. **导入确认路径真的会拒绝**（且拒绝发生在写盘之前，不留残骸）。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.engine.orchestration import load_chain_yaml, parse_chain  # noqa: E402
from luna_agent.teaching.chain_rules import TEACHING_STEP_TYPES, validate_chain  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
BUILTIN = REPO / "chains"
USER = REPO / "data" / "chains"


def _chain(steps: list[dict], entry: str = "s1"):
    """用 dict 列表拼一条最小链路，走真实 `parse_chain`（不绕过结构校验）。"""
    return parse_chain(
        {"id": "probe", "name": "探针", "subject": "通用", "entry": entry, "steps": steps}
    )


def _tags(issues: list[str]) -> set[str]:
    return {t for t in ("R1", "R2", "R3", "R4") for i in issues if f"] {t} " in i}


class TestEachRuleFires:
    """每条规则都要能真的被抓出来——否则是假守卫。"""

    def test_r1_quiz_without_tool_signal(self):
        issues = validate_chain(_chain([
            {"id": "s1", "step": "quiz", "tools": ["ask_user"], "prompt": "出题", "exit": True},
        ]))
        assert _tags(issues) == {"R1"}, issues
        assert "整课零提问" in issues[0], "报错须说清后果"

    def test_r2_prompt_ask_user_not_declared(self):
        issues = validate_chain(_chain([
            {"id": "s1", "step": "explain", "tools": ["read"],
             "prompt": "用 ask_user 出一道题", "exit": True},
        ]))
        assert _tags(issues) == {"R2"}, issues

    def test_r3_tool_completion_without_on_fail(self):
        issues = validate_chain(_chain([
            {"id": "s1", "step": "review", "tools": ["read"], "complete_on": "tool:read",
             "prompt": "取资料", "exit": True},
        ]))
        assert _tags(issues) == {"R3"}, issues

    def test_r4_step_type_outside_vocabulary(self):
        issues = validate_chain(_chain([
            {"id": "s1", "step": "lecture", "prompt": "讲一段", "exit": True},
        ]))
        assert _tags(issues) == {"R4"}, issues
        assert "lecture" in issues[0], "报错须点名那个非法类型"

    def test_compliant_chain_has_no_issues(self):
        issues = validate_chain(_chain([
            {"id": "s1", "step": "decompose", "tools": ["read"], "complete_on": "tool:read",
             "on_fail": "s2", "prompt": "先读资料", "next": "s2"},
            {"id": "s2", "step": "explain", "prompt": "讲要点", "next": "s3"},
            {"id": "s3", "step": "quiz", "tools": ["ask_user"], "complete_on": "tool:ask_user",
             "on_fail": "s4", "prompt": "用 ask_user 出题", "next": "s4"},
            {"id": "s4", "step": "review", "prompt": "收尾", "exit": True},
        ]))
        assert issues == [], issues

    def test_vocabulary_is_the_shared_five(self):
        """词汇表是喂给老师看的（R4 报错里会列出），别悄悄改。"""
        assert TEACHING_STEP_TYPES == frozenset({"decompose", "explain", "quiz", "run", "review"})


class TestRealFilesBaseline:
    """真实文件的基线——数字变了要么是模板改了，要么是规则松了。"""

    def test_builtin_templates_all_clean(self):
        files = sorted(BUILTIN.glob("*.yaml"))
        assert files, "chains/ 下必须有内置模板"
        for p in files:
            issues = validate_chain(load_chain_yaml(p))
            assert issues == [], f"{p.name}: {issues}"

    def test_generated_demo_chain_is_clean(self):
        """备课卡生成器产出的链路必须过——否则「三层结构保证」是空话。"""
        p = USER / "binary-search-boundary.yaml"
        if not p.is_file():
            import pytest
            pytest.skip("演示链未生成（跑 scripts/lesson_card.py 可复现）")
        assert validate_chain(load_chain_yaml(p)) == []

    def test_known_noncompliant_user_chain_is_caught(self):
        """2026-08-18 手写的那份：R3 一条（s3 tool 完成步缺 on_fail），导入时曾被全放行。"""
        p = USER / "project-computer-vision.yaml"
        if not p.is_file():
            import pytest
            pytest.skip("该用户链不存在")
        issues = validate_chain(load_chain_yaml(p))
        assert _tags(issues) == {"R3"}, issues
        assert "[s3]" in issues[0], issues


class TestImportPathRejects:
    """导入确认必须**拒绝**违规链路，且拒绝在写盘之前。"""

    BAD = (
        "id: probe\nname: 探针\nsubject: 通用\nentry: s1\nsteps:\n"
        "  - id: s1\n    step: quiz\n    tools: [ask_user]\n    prompt: 出题\n    exit: true\n"
    )
    GOOD = (
        "id: probe\nname: 探针\nsubject: 通用\nentry: s1\nsteps:\n"
        "  - id: s1\n    step: quiz\n    tools: [ask_user]\n    complete_on: tool:ask_user\n"
        "    on_fail: s2\n    prompt: 用 ask_user 出题\n    next: s2\n"
        "  - id: s2\n    step: review\n    prompt: 收尾\n    exit: true\n"
    )

    def _server(self, tmp_path, monkeypatch):
        from luna_agent import server

        monkeypatch.setattr(server, "_runtime_root", lambda: str(tmp_path))
        return server

    def test_rejects_and_writes_nothing(self, tmp_path, monkeypatch):
        server = self._server(tmp_path, monkeypatch)
        r = server.chain_import_confirm(server.ChainImportRequest(name="probe", yaml=self.BAD))
        assert r["ok"] is False, r
        assert any("R1" in i for i in r.get("issues") or []), r
        assert "拒绝导入" in r["error"], "错误信息要让人知道是「被拒」而不是「写失败」"
        # 关键：拒绝必须发生在写盘之前，目录里不能留残骸
        assert not (tmp_path / "data" / "chains" / "probe.yaml").exists()
        assert not list((tmp_path / "data" / "chains").glob("*.tmp-*")) if (tmp_path / "data" / "chains").is_dir() else True

    def test_compliant_chain_still_lands(self, tmp_path, monkeypatch):
        """防「加校验把正常导入也掐死」——合规链必须照常落盘。"""
        server = self._server(tmp_path, monkeypatch)
        r = server.chain_import_confirm(server.ChainImportRequest(name="probe", yaml=self.GOOD))
        assert r["ok"] is True, r
        assert (tmp_path / "data" / "chains" / "probe.yaml").is_file()


class TestTemplateListExposesIssues:
    """列表接口要带出规则问题——否则**已经导入的**违规链路永远看不见
    （导入校验只管新导入的，管不了存量）。"""

    def test_list_marks_noncompliant_template(self):
        from luna_agent import server

        data = server.chain_templates()  # 只读真实目录，不落盘
        assert data["ok"] is True
        by_name = {t["name"]: t for t in data["templates"]}

        bad = by_name.get("project-computer-vision")
        if bad is None or bad.get("id") is None:
            import pytest
            pytest.skip("该用户链不存在或解析失败")
        assert any("R3" in i for i in bad.get("issues") or []), bad

        demo = by_name.get("binary-search-boundary")
        if demo and demo.get("id"):
            assert demo.get("issues") == [], demo
