"""L6 压缩召回评测 harness（v2.27 吸收 hermes evals/compaction，教学版简化）。

测压缩的「召回成本」而非 token 数（对齐 hermes 方法论）：
  1) 生成真实长教学转录（含嵌入的金标事实，覆盖 head/middle/tail 三区）
  2) ContextCompressor 压缩（或对照：不压缩 = 召回天花板）
  3) 新 LLM 仅凭压缩后上下文逐题作答
  4) 2/1/0 判分 → 「召回准确率 vs 保留 token」记分卡 + 分区哨兵

用法：
    python scripts/compression_recall_eval.py            # 真 LLM 跑分（需 DEEPSEEK_API_KEY）
    python scripts/compression_recall_eval.py --quick     # 小样本快速跑

纯函数（extract_golden_facts / score_recall / region_buckets）可被单测直接引用。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.engine.messages import content_text
from luna_agent.teaching.compressor import ContextCompressor

# 金标事实标记：转录行内嵌入，harness 抽取为召回问题
# 格式: [FACT:<region>] 问题 | 答案
_FACT_RE = "[FACT:"
_REGIONS = ("head", "middle", "tail")

# 种子固定：转录生成可复现（评测可对比历史结果）
_FIXTURE_SEED = 20260825


def classify_region(index: int, total: int) -> str:
    """按位置三分转录：index/total → head / middle / tail。"""
    if total <= 0:
        return "tail"
    r = index / total
    if r < 0.33:
        return "head"
    if r < 0.66:
        return "middle"
    return "tail"


def extract_golden_facts(transcript: list[dict[str, Any]]) -> list[dict[str, str]]:
    """从转录抽取金标事实：[FACT:region] 问题 | 答案 行 → 事实清单。

    无标记时的兜底：不产出（避免把噪音当金标）。region 以标记为准，
    缺失时按消息位置三分归类。
    """
    facts: list[dict[str, str]] = []
    for i, m in enumerate(transcript):
        text = content_text(m.get("content", ""))
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith(_FACT_RE):
                continue
            rest = line[len(_FACT_RE):]
            if "]" not in rest:
                continue
            tag, body = rest.split("]", 1)
            region = tag if tag in _REGIONS else classify_region(i, len(transcript))
            if "|" not in body:
                continue
            question, answer = body.split("|", 1)
            question, answer = question.strip(), answer.strip()
            if not question or not answer:
                continue
            facts.append({
                "id": f"f{len(facts) + 1}",
                "question": question,
                "answer": answer,
                "region": region,
            })
    return facts


def score_recall(facts: list[dict[str, str]], answers: dict[str, str]) -> dict[str, Any]:
    """2/1/0 判分：exact=2（完整命中）/ partial=1 / miss=0。

    answers: fact id → 模型回答原文。判定为子串包含（答案 4 字以上）
    或归一化相等——金标答案在生成时选用唯一措辞，宽容子串即可。
    """
    def norm(s: str) -> str:
        return "".join(s.split()).replace("（", "(").replace("）", ")").lower()

    exact = partial = miss = 0
    for f in facts:
        ans = norm(answers.get(f["id"], ""))
        gold = norm(f["answer"])
        if not ans:
            miss += 1
        elif ans == gold or (len(gold) >= 4 and gold in ans):
            exact += 1
        elif len(gold) >= 4 and any(g in ans for g in (gold[: len(gold) // 2], gold[-len(gold) // 2:])):
            partial += 1
        else:
            miss += 1
    return {
        "total": len(facts), "exact": exact, "partial": partial, "miss": miss,
        "score": exact * 2 + partial,
    }


def region_buckets(by_region: dict[str, int]) -> dict[str, int]:
    """三区计数归一（缺区补 0）。"""
    return {r: int(by_region.get(r, 0)) for r in _REGIONS}


def make_fixture(n_turns: int = 30, seed: int = _FIXTURE_SEED) -> list[dict[str, Any]]:
    """生成可复现的长教学转录（一元二次方程主题），嵌入三区金标事实。

    事实密度 1 个/轮（topic 轮不嵌入），覆盖 head/middle/tail。
    """
    import random

    rng = random.Random(seed)
    topics = [
        ("判别式", "判别式 Δ=b²-4ac 判断根：Δ>0 两实根，Δ=0 重根，Δ<0 无实根"),
        ("韦达定理", "x₁+x₂=-b/a，x₁x₂=c/a"),
        ("配方法", "x²+bx+c=0 配方为 (x+b/2)²=(b/2)²-c"),
        ("因式分解", "ax²+bx+c=0 先看能否十字相乘 (px+q)(rx+s)=0"),
    ]
    questions = [
        "Δ 与根的关系是什么？",
        "两根之和与两根之积公式？",
        "配方法的关键步骤？",
        "十字相乘的条件？",
    ]
    transcript: list[dict[str, Any]] = []
    for i in range(n_turns):
        idx = i % len(topics)
        topic, fact_text = topics[idx]
        region = classify_region(i, n_turns)
        turn_id = (i // len(topics)) + 1
        transcript.append({
            "role": "user",
            "content": f"第 {turn_id} 轮：{topic} 我不太懂，再讲一遍。",
        })
        answer = fact_text
        if i % 3 == 0:
            answer += f"\n[FACT:{region}] {questions[idx]} | {fact_text.split('，')[0]}"
        transcript.append({"role": "assistant", "content": answer})
    return transcript


def _ask_all(llm: Any, context: list[dict[str, Any]], facts: list[dict[str, str]]) -> dict[str, str]:
    """逐题提问：仅凭给定上下文作答（每问一问，防模型用前题答案串场）。"""
    answers: dict[str, str] = {}
    for f in facts:
        messages = list(context) + [
            {"role": "user",
             "content": f"只根据上面的对话内容回答，不要发挥：{f['question']}\n（若上下文中没有该信息，回答「未知」）"},
        ]
        try:
            if hasattr(llm, "chat"):
                resp = llm.chat(messages)
            else:
                parts: list[str] = []
                for chunk in llm.chat_stream(messages):
                    if chunk.choices and chunk.choices[0].delta.content:
                        parts.append(chunk.choices[0].delta.content)
                resp = "".join(parts)
            answers[f["id"]] = str(resp or "")
        except Exception as e:  # noqa: BLE001 — 单题失败记 miss，不中断
            answers[f["id"]] = f"(error: {e})"
    return answers


def _kept_chars(messages: list[dict[str, Any]]) -> int:
    return sum(len(content_text(m.get("content", ""))) for m in messages)


def evaluate(
    llm: Any,
    compressor: ContextCompressor | None,
    transcript: list[dict[str, Any]],
    facts: list[dict[str, str]],
    keep_recent: int = 6,
) -> dict[str, Any]:
    """跑一次评估：对照组（不压缩，召回天花板） vs 压缩组。

    返回记分卡：对照组/压缩组的得分与三区召回、保留字符占比。
    """
    control_answers = _ask_all(llm, transcript, facts)
    control = score_recall(facts, control_answers)

    if compressor is None:
        return {"control": control, "compressed": None, "keep_ratio": 1.0}

    compressed = compressor.compress(transcript, keep_recent=keep_recent)
    comp_answers = _ask_all(llm, compressed, facts)
    comp = score_recall(facts, comp_answers)
    return {
        "control": control,
        "compressed": comp,
        "keep_ratio": _kept_chars(compressed) / max(_kept_chars(transcript), 1),
    }


def region_recall(facts: list[dict[str, str]], answers: dict[str, str]) -> dict[str, int]:
    """按区召回命中数（partial 及以上算召回）。"""
    out: dict[str, int] = {}
    for f in facts:
        ans = answers.get(f["id"], "")
        if not ans or ans.startswith("(error"):
            continue
        norm_ans = "".join(ans.split()).lower()
        norm_gold = "".join(f["answer"].split()).lower()
        hit = norm_ans == norm_gold or (
            len(norm_gold) >= 4 and norm_gold in norm_ans
        )
        if hit:
            out[f["region"]] = out.get(f["region"], 0) + 1
    return region_buckets(out)


def _scorecard(results: dict[str, Any], facts: list[dict[str, str]]) -> str:
    lines = [
        "=== 压缩召回评测记分卡 ===",
        f"金标事实: {len(facts)} 条（head/middle/tail 分区哨兵）",
    ]
    for label, key in (("对照组（不压缩）", "control"), ("压缩组", "compressed")):
        s = results.get(key)
        if s is None:
            continue
        lines.append(
            f"{label}: {s['exact']}×2 + {s['partial']}×1 / {s['total']} 条 = {s['score']}"
            f"（{s['score'] / max(s['total'] * 2, 1):.0%} 召回）"
        )
    if results.get("compressed") is not None:
        c = results["compressed"]
        t = results["control"]
        ceiling = t["score"]
        lines.append(f"保留内容: {results['keep_ratio']:.0%}（token 成本降低 ≈ {1 - results['keep_ratio']:.0%}）")
        lines.append(f"压缩召回损失: {max(ceiling - c['score'], 0)} 分（对照天花板 {ceiling}）")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="L6 压缩召回评测（hermes compaction 教学版）")
    parser.add_argument("--turns", type=int, default=30, help="转录轮数（事实密度 1/3 轮）")
    parser.add_argument("--keep-recent", type=int, default=6, help="压缩保留最近 N 条消息")
    parser.add_argument("--aux-model", default=None, help="压缩用弱模型（默认主模型）")
    args = parser.parse_args()

    from luna_agent.engine.llm import LLMClient

    llm = LLMClient()
    transcript = make_fixture(n_turns=args.turns)
    facts = extract_golden_facts(transcript)
    if not facts:
        print("未抽取到金标事实（fixture 异常）")
        return 1
    compressor = ContextCompressor(llm, aux_model=args.aux_model)
    results = evaluate(llm, compressor, transcript, facts, keep_recent=args.keep_recent)
    print(_scorecard(results, facts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
