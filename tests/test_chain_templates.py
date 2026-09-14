"""链路模板库校验 — chains/*.yaml 全部可解析、迁移目标完整（模板永不腐化）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from luna_agent.engine.orchestration import load_chain_yaml  # noqa: E402
from luna_agent.teaching.chain_rules import validate_chain  # noqa: E402

_CHAINS_DIR = Path(__file__).resolve().parent.parent / "chains"

# 教学规则与环节词汇表已抽到 teaching/chain_rules.py——导入路径与这里共用同一份实现，
# 避免「内置模板守住了、用户导入的链路没人管」（2026-09-14 实测到该缺口）。


def _templates():
    return sorted(_CHAINS_DIR.glob("*.yaml"))


def test_template_dir_exists_and_not_empty():
    assert _CHAINS_DIR.is_dir()
    assert _templates(), "chains/ 下至少要有模板（教学链路模板库必须完善）"


def test_every_template_parses():
    for p in _templates():
        chain = load_chain_yaml(p)
        assert chain.entry in chain.steps, f"{p.name}: entry 悬空"


def test_templates_use_signal_fields():
    """模板库必须示范 v2 信号字段：至少一个模板用 complete_on/on_outcome/timeout_s。"""
    signal_used = False
    for p in _templates():
        chain = load_chain_yaml(p)
        for s in chain.ordered_steps():
            if s.complete_on or s.on_outcome or s.timeout_s:
                signal_used = True
    assert signal_used, "模板库需使用 complete_on / on_outcome / timeout_s 信号字段"


@pytest.mark.parametrize("tag", ["R1", "R2", "R3", "R4"])
def test_templates_pass_teaching_rules(tag):
    """内置模板必须通过全部教学规则（R1 quiz 信号 / R2 ask_user 白名单 /
    R3 tool 步 on_fail / R4 环节词汇），按标签分别断言——这样坏了能立刻看出是哪条。

    判据来自 `teaching/chain_rules.py`，与导入校验**同一份实现**。
    """
    for p in _templates():
        bad = [i for i in validate_chain(load_chain_yaml(p)) if f"] {tag} " in i]
        assert not bad, f"{p.name} 违反 {tag}: " + "; ".join(bad)
