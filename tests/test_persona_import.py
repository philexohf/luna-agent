"""自定义导师导入/导出测试 — v2.14 阶段 3（JSON 模板 + md + subject/skills + 注册表双目录）。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.persona import ManifestError, list_personas, parse_persona  # noqa: E402

MD = """---
id: historian
name: 史官
role: 历史导师
tagline: 通晓古今
subject: 历史
skills: [quiz, chinese]
tools: [chinese_quiz]
---
我是史官，带你读史。
"""


class TestManifestExtension:
    def test_subject_and_skills_parsed(self):
        m = parse_persona(MD, source="<test>")
        assert m.subject == "历史"
        assert m.skills == ("quiz", "chinese")
        assert m.tools == ("chinese_quiz",)

    def test_unknown_tool_rejected(self):
        bad = MD.replace("tools: [chinese_quiz]", "tools: [evil_tool]")
        with pytest.raises(ManifestError, match="未知工具名"):
            parse_persona(bad, source="<test>")

    def test_bad_skill_name_rejected(self):
        bad = MD.replace("skills: [quiz, chinese]", "skills: [Bad Name!]")
        with pytest.raises(ManifestError, match="skills 名非法"):
            parse_persona(bad, source="<test>")


class TestRegistryDualDir:
    def test_imported_dir_scanned(self, tmp_path):
        prompts = tmp_path / "prompts"
        (prompts / "personas").mkdir(parents=True)
        (prompts / "personas" / "luna.md").write_text(
            "---\nid: luna\nname: 露娜\nrole: 理性架构\ntagline: 月光\n---\n我是露娜。\n", encoding="utf-8")
        imported = tmp_path / "imported_personas"
        imported.mkdir()
        (imported / "historian.md").write_text(MD, encoding="utf-8")
        registry, errors = list_personas(str(prompts), imported_dir=str(imported))
        assert errors == []
        assert set(registry) == {"luna", "historian"}
        assert registry["historian"].subject == "历史"

    def test_imported_id_conflict_with_official(self, tmp_path):
        prompts = tmp_path / "prompts"
        (prompts / "personas").mkdir(parents=True)
        (prompts / "personas" / "luna.md").write_text(
            "---\nid: luna\nname: 露娜\nrole: 理性架构\ntagline: 月光\n---\n我是露娜。\n", encoding="utf-8")
        imported = tmp_path / "imported_personas"
        imported.mkdir()
        (imported / "luna.md").write_text(
            "---\nid: luna\nname: 冒名者\nrole: x\ntagline: y\n---\n正文\n", encoding="utf-8")
        registry, errors = list_personas(str(prompts), imported_dir=str(imported))
        assert any("重复" in e or "冲突" in e for e in errors)
        assert registry["luna"].name == "露娜"  # 官方优先


class TestImportedPersonaRuntime:
    def test_persona_manifest_prefers_registry(self):
        """P1-1 修复：导入导师必须命中注册表（旧版只读 prompts/personas/，人格/工具/技能全失效）。"""
        import types
        from luna_agent.teaching.agent import TeachingAgent

        m = parse_persona(MD, source="<import>")
        stub = types.SimpleNamespace(
            _persona_registry={"historian": m, "luna": "official"},
            _read_prompt_file=lambda p: None,  # 文件读取全部失败——registry 必须兜住
            logger=None,
        )
        got = TeachingAgent._persona_manifest(stub, "historian")
        assert got is m
        assert got.tools == ("chinese_quiz",)
        assert got.subject == "历史"

    def test_persona_manifest_falls_back_to_file(self):
        """未注册风格仍走文件回退（旧路径兼容）。"""
        import types
        from luna_agent.teaching.agent import TeachingAgent

        stub = types.SimpleNamespace(
            _persona_registry={},
            _read_prompt_file=lambda p: MD,  # 回退读文件（内容即 historian）
            logger=None,
        )
        got = TeachingAgent._persona_manifest(stub, "historian")
        assert got is not None and got.id == "historian"


class TestImportEndpointAuth:
    def test_import_requires_admin(self, monkeypatch):
        """P1-2 修复：学员导入导师模板 → 403（写全局目录 + 热刷新所有实例必须限权）。"""
        from unittest.mock import Mock

        import luna_agent.server as server_mod

        monkeypatch.setattr(server_mod, "_user_store", Mock(is_admin=lambda u: False))
        monkeypatch.setattr(server_mod, "_request_user", Mock(get=lambda: "student"))
        req = Mock(json_template="", markdown="")
        resp = server_mod.import_persona(req)
        assert resp.status_code == 403

    def test_export_rejects_illegal_pid(self, monkeypatch):
        """P3-3：export 的 pid 必须匹配 id 格式（防御路径穿越）。"""
        from unittest.mock import Mock

        import luna_agent.server as server_mod

        monkeypatch.setattr(server_mod, "get_agent", lambda: Mock(_persona_registry={}))
        resp = server_mod.export_persona("../../etc")
        assert resp["ok"] is False and "非法" in resp["error"]
