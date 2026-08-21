"""引擎边界守卫测试（Phase B P0，2026-08-19）——分层契约的可执行检查。

1. 词表禁令：engine/ 内任何 .py 不得出现教学领域词。
2. import 方向：engine/ 不得 import teaching（教学应用层），
   只允许引擎内部 / 标准库 / 第三方依赖。
"""

import re
import sys
from pathlib import Path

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
