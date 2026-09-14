"""教学链路的「教学规则」校验（教学层——引擎零教学观点）。

分工
----
`engine/orchestration.py::parse_chain` 只做**结构**校验（字段类型、entry 不悬空、
step id 唯一……），对「这条链路能不能真的上好一节课」一无所知——那是教学观点，
不该进引擎（ADR #21）。

这些教学规则原先**只活在** `tests/test_chain_templates.py` 里，而那个测试只扫内置
`chains/`：用户从管理后台导入的 `data/chains/*.yaml` **一条都不过**。
实测后果（2026-09-14）：作者 2026-08-18 手写的
`data/chains/project-computer-vision.yaml` 违反 R3 与 R4 两条，**导入预览却全放行**。

四条规则，每条都对应一次实测事故
--------------------------------
R1 `quiz` 步必须声明 tool 完成信号 —— 否则模型「说句话就溜过去」，整课零提问。
R2 prompt 提到 `ask_user` 必须把它声明进 `tools` —— 否则模型调用被执行层拒绝
   （2026-08-18 监控发现：某 review 步 prompt 说「用 ask_user」而 `tools=[read]`）。
R3 `tool:` 完成步必须声明 `on_fail` —— 否则模型不配合时整课提前终止
   （2026-08-19 验收：code-debug 的 s2 零提问即断）。
R4 `step` 类型必须在教学词汇表内 —— 引擎只认自由字符串，名字写错**不会报错**，
   只会静默不匹配任何环节语义。

用法
----
    issues = validate_chain(chain)      # 空列表 = 通过
    if issues: ...                      # 每条含「环节 id + 后果」，可直接回显给老师

调用点：`server.py` 的导入预览 / 导入确认（拒绝级）、`/api/chain/templates`（可见性）、
`tests/test_chain_templates.py`（内置模板库守卫）。
"""

from __future__ import annotations

from typing import Any

# 教学环节类型词汇表（引擎零教学观点：词汇归教学层，见 test_chain_templates 的历史注释）
TEACHING_STEP_TYPES = frozenset({"decompose", "explain", "quiz", "run", "review"})


def validate_chain(chain: Any) -> list[str]:
    """校验一条链路的教学规则，返回违规说明列表（空 = 通过）。

    每条说明的格式：`[环节 id] R{n} <说清后果>`——可直接回显给老师，
    不必再翻译。判据与 `tests/test_chain_templates.py` 同源（单一实现，防两处漂移）。
    """
    issues: list[str] = []

    for s in chain.ordered_steps():
        complete_on = s.complete_on or ""
        tools = s.tools or []

        # R1：quiz 步的完成信号必须是工具（软陈述已被实机证明失效）
        if s.step == "quiz" and not complete_on.startswith("tool"):
            issues.append(
                f"[{s.id}] R1 quiz 步未声明 tool 完成信号（应写 complete_on: tool:ask_user）"
                " —— 模型会只说话就溜过去，整课零提问"
            )

        # R2：prompt 要求调用的工具必须在白名单里（否则被执行层拒绝）
        if "ask_user" in (s.prompt or "") and "ask_user" not in tools:
            issues.append(
                f"[{s.id}] R2 prompt 提到 ask_user，但 tools 未声明它 —— 模型调用会被执行层拒绝"
            )

        # R3：tool 完成步必须有失败的兜底去向
        if complete_on.startswith("tool:") and not s.on_fail:
            issues.append(
                f"[{s.id}] R3 tool 完成步缺 on_fail —— 模型不配合时会终止整课"
                "（应指向补救步或直接 exit）"
            )

        # R4：环节类型不能是词汇表外的自由字符串
        if s.step not in TEACHING_STEP_TYPES:
            issues.append(
                f"[{s.id}] R4 环节类型「{s.step}」不在教学词汇表 {sorted(TEACHING_STEP_TYPES)} 内"
            )

    return issues
