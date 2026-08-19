"""英语课标出题测试 — 参数校验 / 超纲判定 / 基准块注入 / 工具接入。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.config import DEFAULT_CONFIG, load_config  # noqa: E402
from luna_agent.teaching.english import build_instruction_block, validate_request  # noqa: E402

GRADES = DEFAULT_CONFIG["english"]["grades"]


class TestValidateRequest:
    def test_valid_grade_and_knowledge_points(self):
        assert validate_request(GRADES, 5, ["一般过去时"]) is None

    def test_grade_out_of_range(self):
        w = validate_request(GRADES, 2, ["一般现在时"])
        assert "3-6" in w

    def test_missing_knowledge_points(self):
        w = validate_request(GRADES, 5, [])
        assert "参数不全" in w

    def test_knowledge_point_out_of_grade_scope(self):
        """5 年级请求 6 年级语法 → 超纲警告。"""
        w = validate_request(GRADES, 5, ["现在进行时"])
        assert "超出小学英语范围" in w
        assert "现在进行时" in w

    def test_missing_grade_entry(self):
        w = validate_request({"4": {"grammar": ["一般现在时"]}}, 5, ["一般过去时"])
        assert "配置缺少" in w


class TestInstructionBlock:
    def test_block_contains_grade_baseline_and_format_notes(self):
        block = build_instruction_block(GRADES, 5, "人教版", "single_choice", 3, ["一般过去时"])
        assert "年级: 5" in block
        assert "travel" in block  # 5 年级词汇基准注入
        assert "一般过去时" in block
        assert "80-120" in block  # 5-6 年级阅读词数限制
        assert "纯 JSON" in block
        assert "泄底" in block


class TestEnglishQuizTool:
    def test_tool_validates_and_returns_block(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        tools = {t.name: t for t in make_tools(str(tmp_path), english_grades=GRADES)}
        assert "english_quiz" in tools
        out = tools["english_quiz"].handler({
            "grade": 5,
            "knowledge_points": ["一般过去时"],
            "question_type": "single_choice",
            "count": 3,
        })
        assert out.startswith("[english-quiz]")
        assert "travel" in out

    def test_tool_rejects_out_of_scope_knowledge_point(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        tools = {t.name: t for t in make_tools(str(tmp_path), english_grades=GRADES)}
        out = tools["english_quiz"].handler({"grade": 3, "knowledge_points": ["现在进行时"]})
        assert "参数校验未通过" in out
        assert "超出小学英语范围" in out

    def test_tool_rejects_bad_grade(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        tools = {t.name: t for t in make_tools(str(tmp_path), english_grades=GRADES)}
        out = tools["english_quiz"].handler({"grade": 7, "knowledge_points": ["一般现在时"]})
        assert "参数校验未通过" in out

    def test_agent_injects_config_grades(self, tmp_path, monkeypatch):
        """agent 从配置 english.grades 注入工具（与 config.yaml 同步的默认路径）。"""
        import luna_agent.teaching.agent as agent_mod

        monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))
        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        from luna_agent.teaching.agent import TeachingAgent

        agent = TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),  # DEFAULT_CONFIG
            fresh=True,
        )
        assert "english_quiz" in agent.tool_map
        out = agent.tool_map["english_quiz"].handler({"grade": 5, "knowledge_points": ["一般过去时"]})
        assert "travel" in out  # DEFAULT_CONFIG 基准生效
