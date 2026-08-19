"""链路模板库校验 — chains/*.yaml 全部可解析、迁移目标完整（模板永不腐化）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.engine.orchestration import load_chain_yaml  # noqa: E402

_CHAINS_DIR = Path(__file__).resolve().parent.parent / "chains"

# 教学环节类型词汇表（引擎零教学观点：词汇校验归教学层——模板永不腐化）
_TEACHING_STEP_TYPES = frozenset({"decompose", "explain", "quiz", "run", "review"})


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


def test_quiz_steps_declare_ask_user_completion():
    """quiz 类 step 若不声明工具完成信号，模型可能只说话就溜过去——忠实度要求。"""
    for p in _templates():
        chain = load_chain_yaml(p)
        for s in chain.ordered_steps():
            if s.step == "quiz" and not (s.complete_on or "").startswith("tool"):
                assert False, f"{p.name}/{s.id}: quiz 步必须声明 tool 完成信号（如 complete_on: tool:ask_user）"


def test_steps_mentioning_ask_user_declare_tool():
    """prompt 提到 ask_user 的 step 必须把 ask_user 声明进 tools（模板自洽，2026-08-18 监控修复：
    曾出现 review 步 prompt 说「用 ask_user」但 tools=[read]，模型调 ask_user 被执行层拒绝）。"""
    for p in _templates():
        chain = load_chain_yaml(p)
        for s in chain.ordered_steps():
            if "ask_user" in (s.prompt or "") and "ask_user" not in (s.tools or []):
                assert False, f"{p.name}/{s.id}: prompt 提到 ask_user 但 tools 未声明"


def test_tool_completion_steps_declare_on_fail():
    """tool:{name} 完成步必须声明 on_fail（2026-08-19 验收修复）：
    模型不配合时走纠正上限 failover——无 on_fail 会终止整课（实测 code-debug s2 零提问即断）。"""
    for p in _templates():
        chain = load_chain_yaml(p)
        for s in chain.ordered_steps():
            if (s.complete_on or "").startswith("tool:") and not s.on_fail:
                assert False, f"{p.name}/{s.id}: tool 完成步必须声明 on_fail（兜底防整课终止）"


def test_step_types_within_teaching_vocabulary():
    """环节类型词汇表归教学层（引擎只认自由字符串）：模板不得用词汇表外类型。"""
    for p in _templates():
        chain = load_chain_yaml(p)
        for s in chain.ordered_steps():
            if s.step not in _TEACHING_STEP_TYPES:
                assert False, f"{p.name}/{s.id}: 未知教学环节类型「{s.step}」（词汇表: {sorted(_TEACHING_STEP_TYPES)}）"
