"""对3 prompt caching 量化先行（v2.27 吸收 hermes 对3，先量化收益再动）。

测算对象：TeachingAgent._build_system_prompt 的各装配块（复用真实装配路径）：
  静态块（跨 turn 稳定 → 可作缓存前缀）: persona / skills / style / rag / phase / 骨架
  动态块（会话中变化 → 使前缀失效、每次全量重发）: memory_index / profile_block / skills_block

方法：模拟一次 10 轮教学会话的事件时间线（memory_save ×2、技能卡沉淀+命中、
画像合成），每轮重算装配并记录各块字符 → 输出 token 账本与重构收益估算
（1 token ≈ 1.2 字符，对齐 teaching/agent.py 的换算口径）。

用法：python scripts/prompt_cache_ledger.py [--turns N]
输出即 ADR 依据：数字支持「静态骨架 + 动态段会话开始只注一次」重构才动工。
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 环境变量须在导入 TeachingAgent 前设置（LLMClient 构造时读）
os.environ.setdefault("DEEPSEEK_API_KEY", "ledger-dummy-key")

_REPO_ROOT = Path(__file__).resolve().parent.parent
import luna_agent.teaching.agent as agent_mod  # noqa: E402
from luna_agent.engine.context import build_system_prompt  # noqa: E402
from luna_agent.teaching.agent import TeachingAgent  # noqa: E402

# 每个动态块的「稳定 = 与上一轮文本相同」判定只依赖该块自身
BLOCK_LABELS = ("memory_index", "profile_block", "skills_block")


def _token_estimate(chars: int) -> int:
    return int(chars / 1.2)


def _make_agent(project_root: str) -> TeachingAgent:
    """临时 agent_root：prompts 素材复制进去、运行时数据（memory/skills）落 tmp——

    保证可复现且不污染真实仓库的 memory/learner。
    """
    tmp_root = tempfile.mkdtemp(prefix="luna-ledger-")
    shutil.copytree(str(_REPO_ROOT / "prompts"), os.path.join(tmp_root, "prompts"))
    agent_mod.agent_root = lambda: tmp_root
    return TeachingAgent(project_root=project_root, fresh=True)


def _measure(agent: TeachingAgent) -> dict[str, int]:
    """按 _build_system_prompt 的装配方式逐块测字符数（不重建整 prompt）。"""
    memory_index = agent.memory.as_index() if agent.config.get("memory").get("enabled", True) else ""
    if memory_index and memory_index.startswith("（"):
        memory_index = ""
    profile_block = agent.profile.as_prompt_block()
    skills_block = agent.skill_store.render_skills_block()
    return {
        "memory_index": len(memory_index),
        "profile_block": len(profile_block),
        "skills_block": len(skills_block),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="对3 prompt caching 装配 token 账本")
    parser.add_argument("--turns", type=int, default=10, help="模拟会话轮数")
    args = parser.parse_args()

    agent = _make_agent(os.getcwd())

    # 静态块：只测一次（persona/skills/style/rag/phase/骨架——turn 内不变）
    persona = agent._load_persona(agent.config.get("agent").get("persona_path"))
    skills = agent._load_skills(agent.style)
    style_block = agent._load_style(agent.style)
    rag_block = "\n\n# RAG 知识库\n\n..." if agent._rag_enabled else ""
    phase = agent.phase_prompt
    skeleton = build_system_prompt(agent.project_root, identity=persona, extra_skills="")
    static_chars = len(persona) + len(skills) + len(style_block) + len(rag_block) + len(phase) + len(skeleton)

    # 动态块逐轮跟踪（含基线 turn 0）
    prev: dict[str, int] = {}
    turns: list[dict[str, int]] = []
    for i in range(args.turns):
        # 事件时间线（代表性教学会话）：
        if i == 2:
            agent.memory.save("判别式讲法", "配方法引入后学生第一次做对，先讲几何意义", append=False, kind="procedure")
        if i == 4:
            agent.skill_store.record_skill("一元二次方程", "先用判别式判断根的情况", evidence="当场做对")
        if i == 6:
            agent.memory.save("循环边界", "for i in range(n) 注意左闭右开，学生已纠正", append=False, kind="procedure")
        if i == 7:
            agent.skill_store.hit_skill("一元二次方程")
        if i == 9:
            # 画像合成（复用真实写入路径：LLM 摘要落 learner-profile.md）
            agent.profile.write(
                "# 今日学习主题\n- 一元二次方程（判别式/韦达定理）\n"
                "# 强项\n- 代换计算\n# 弱项\n- 根的判别与因式分解混淆\n"
                "# 学习偏好\n- 先讲几何意义再给公式\n# 下一步建议\n- 配方法专项练习"
            )
        turns.append(_measure(agent))

    dynamic_total = sum(sum(t.values()) for t in turns)
    changed_turns: dict[str, int] = {}
    for label in BLOCK_LABELS:
        changes = sum(1 for i in range(1, len(turns)) if turns[i][label] != turns[i - 1][label])
        changed_turns[label] = changes

    total_per_turn = static_chars + sum(turns[-1].values())
    static_pct = static_chars / max(total_per_turn, 1)

    # 收益估算：动态块在会话中变化的轮次里，前缀失效、整段重发
    wasted_chars = sum(turns[i][l] for i in range(1, len(turns)) for l in BLOCK_LABELS
                       if turns[i][l] != turns[i - 1][l])
    refactor_savings = wasted_chars  # 重构后动态段只在会话开始注入一次，会话中不再变化

    print("=== 对3 prompt caching 装配 token 账本 ===")
    print(f"静态块（persona/skills/style/rag/phase/骨架）: {static_chars} 字符 ≈ {_token_estimate(static_chars)} token")
    for label in BLOCK_LABELS:
        final = turns[-1][label]
        print(f"动态块 {label:14s}: 终态 {final} 字符（≈{_token_estimate(final)} token），"
              f"会话中变化 {changed_turns[label]}/{len(turns) - 1} 轮")
    print(f"---\n单轮装配总量: ≈{_token_estimate(total_per_turn)} token，静态占比 {static_pct:.0%}")
    print(f"前缀失效浪费（动态块变化导致整段重发）: {wasted_chars} 字符 ≈ {_token_estimate(wasted_chars)} token / {len(turns) - 1} 轮")
    if args.turns > 1:
        per_turn = _token_estimate(wasted_chars) / (len(turns) - 1)
        print(f"平均每轮 ≈{per_turn:.0f} token（静态块按缓存命中计 0 成本）")
        print(f"重构后估算节省: ≈{_token_estimate(refactor_savings)} token / 会话"
              f"（动态块只注一次，会话中不再变化）")
    verdict = (
        "结论：值得重构（静态占比高 + 动态变化稀疏 → 前缀缓存收益明显）"
        if static_pct > 0.7 and changed_turns.get("memory_index", 0) < len(turns) / 2
        else "结论：收益待观察（动态变化过密/静态占比低，重构优先度下调）"
    )
    print(verdict)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
