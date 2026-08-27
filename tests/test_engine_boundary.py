"""引擎边界守卫测试（Phase B P0，2026-08-19）——分层契约的可执行检查。

1. 词表禁令：engine/ 内任何 .py 不得出现教学领域词。
2. import 方向：engine/ 不得 import teaching（教学应用层），
   只允许引擎内部 / 标准库 / 第三方依赖。
"""

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_ROOT = Path(__file__).resolve().parent.parent
_ENGINE_DIR = _ROOT / "engine"


def _engine_py_files():
    return sorted(_ENGINE_DIR.rglob("*.py"))


def test_engine_dir_exists():
    assert _ENGINE_DIR.is_dir(), "engine/ 包应存在（Phase B 分层）"


def test_engine_zero_teaching_vocabulary():
    """词表禁令：engine 代码零教学词。

    中文词按子串匹配；拉丁词（quiz/learner/persona）按词边界匹配——
    复合目录名（如 imported_personas 跳过清单）不算独立领域标识。
    v2.20 补漏：新增 学情/学科/测验（此前注释残留"学情"未被覆盖）。
    """
    cn_words = ("教学", "学生", "导师", "学员", "学习者", "学习", "学情", "学科", "测验")
    latin_words = ("quiz", "learner", "persona")
    offenders: list[tuple[str, int, str]] = []
    for f in _engine_py_files():
        for line_idx, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            for w in cn_words:
                if w in line:
                    offenders.append((str(f.relative_to(_ROOT)), line_idx, w))
            low = line.lower()
            for w in latin_words:
                if re.search(rf"\b{w}\b", low):
                    offenders.append((str(f.relative_to(_ROOT)), line_idx, w))
    assert not offenders, (
        f"engine 层出现教学领域词，违例:\n"
        + "\n".join(f"  {p}:{ln} → {w}" for p, ln, w in offenders)
    )


def test_engine_import_direction():
    """import 方向：engine 不得依赖 teaching（教学应用层）。"""
    offenders: list[tuple[str, int, str]] = []
    pattern = re.compile(r"^\s*(?:from|import)\s+teaching\b")
    for f in _engine_py_files():
        for line_idx, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            m = pattern.match(line)
            if m:
                offenders.append((str(f.relative_to(_ROOT)), line_idx, m.group(1)))
    assert not offenders, (
        "engine 层反向依赖教学应用层，违例:\n"
        + "\n".join(f"  {p}:{ln} → import {mod}" for p, ln, mod in offenders)
    )


def test_teaching_not_reexport_engine_privates():
    """v2.27 接缝契约：教学层不得 re-export 引擎私有符号（_ 前缀）——
    消费方（测试/工具）直连 engine，teaching 不做引擎的"事实入口"中转。"""
    src = (_ROOT / "teaching" / "tools.py").read_text(encoding="utf-8")
    pattern = re.compile(r"^\s*(?:from|import)\s+luna_agent\.engine\b[^\n]*\b_[A-Za-z]\w*", re.M)
    offenders = [m.group(0).strip()[:100] for m in pattern.finditer(src)]
    assert not offenders, f"teaching/tools.py 中转引擎私有符号:\n" + "\n".join(offenders)


def test_stepresult_public_alias_same_object():
    """v2.27：公开名 StepResult 与兼容别名 _StepResult 是同一类型。"""
    from luna_agent.engine.agent import StepResult, _StepResult

    assert StepResult is _StepResult


class TestAssemblyContract:
    """v2.27 接缝契约显式化：install_builtin_hook 装配层特权入口。"""

    def _agent(self, tmp_path, monkeypatch):
        import luna_agent.teaching.agent as agent_mod

        monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))
        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        return TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            fresh=True,
        )

    def test_install_builtin_accepts_protected_names(self, tmp_path, monkeypatch):
        agent = self._agent(tmp_path, monkeypatch)

        def reflect(step, idx):
            return None

        agent.install_builtin_hook("post", "reflect", reflect)
        assert agent._step_hooks_post["reflect"] is reflect

    def test_install_builtin_rejects_non_protected(self, tmp_path, monkeypatch):
        agent = self._agent(tmp_path, monkeypatch)
        with pytest.raises(ValueError):
            agent.install_builtin_hook("post", "my-hook", lambda *a: None)

    def test_add_step_hook_still_rejects_protected(self, tmp_path, monkeypatch):
        agent = self._agent(tmp_path, monkeypatch)
        with pytest.raises(ValueError):
            agent.add_step_hook("post", lambda *a: None, name="reflect")
