"""english-bench 评测回归：用独立手写的期望词形校验规则推导，并逐规则做结构断言。

用法:
  python scripts/english_bench.py               # 跑全部（每规则 200 抽样）
  python scripts/english_bench.py --samples 20  # 减小抽样（快速自检）
  python scripts/english_bench.py --forms-only  # 只校验词形表，不出题
退出码 0 = 全过，非 0 = 有失败。

设计要点:**期望值来自 english-bench.json（手写），被测值来自 teaching/english.py
的规则推导**。二者独立 —— 这才能抓到 run→running / listen→listening 这类
「规则本身写错」（重读闭音节双写无法从拼写推出）。若两侧都来自同一份代码，测试只会自证。
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from luna_agent.teaching.config import DEFAULT_CONFIG  # noqa: E402
from luna_agent.teaching.english import (  # noqa: E402
    RULE_BY_KNOWLEDGE_POINT,
    _VERB_FRAMES,
    degrees_of,
    make_item,
    past_tense_of,
    plural_of,
    present_participle_of,
    third_person_of,
)

FAILURES: list[str] = []


def check(condition: bool, message: str) -> None:
    if not condition:
        FAILURES.append(message)


def check_forms(bench: dict) -> int:
    """词形表逐条对照（不规则表全量过一遍）。"""
    total = 0

    expected_verbs = bench["verbs"]
    check(
        set(expected_verbs) == set(_VERB_FRAMES),
        "动词池与基准表不一致：仅基准表有 "
        f"{sorted(set(expected_verbs) - set(_VERB_FRAMES))}，仅生产有 {sorted(set(_VERB_FRAMES) - set(expected_verbs))}",
    )
    for verb, (third, past, ing) in expected_verbs.items():
        if verb not in _VERB_FRAMES:
            continue
        total += 3
        check(third_person_of(verb) == third, f"三单 {verb}: 得 {third_person_of(verb)}，期望 {third}")
        check(past_tense_of(verb) == past, f"过去式 {verb}: 得 {past_tense_of(verb)}，期望 {past}")
        check(present_participle_of(verb) == ing, f"现在分词 {verb}: 得 {present_participle_of(verb)}，期望 {ing}")

    for noun, plural in bench["plurals"].items():
        total += 1
        check(plural_of(noun) == plural, f"复数 {noun}: 得 {plural_of(noun)}，期望 {plural}")

    for adjective, (comparative, superlative) in bench["degrees"].items():
        total += 2
        got = degrees_of(adjective)
        check(got[0] == comparative, f"比较级 {adjective}: 得 {got[0]}，期望 {comparative}")
        check(got[1] == superlative, f"最高级 {adjective}: 得 {got[1]}，期望 {superlative}")

    # 双写规则不能靠拼写猜：这两组词形只有重音不同，规则若写错必然互相矛盾
    check(present_participle_of("run") == "running", "run 的 -ing 应双写 n")
    check(present_participle_of("listen") == "listening", "listen 的 -ing 不双写")
    check(present_participle_of("visit") == "visiting", "visit 的 -ing 不双写")
    total += 3
    return total


def check_rule_coverage(bench: dict) -> int:
    """每条规则的「年级 + 知识点」必须与 config.yaml 的语法基准对得上，
    否则 validate_request 会先判超纲，规则永远走不到。"""
    grades = DEFAULT_CONFIG["english"]["grades"]
    total = 0
    for rule, spec in bench["rules"].items():
        total += 1
        kp = spec["knowledge_point"]
        check(
            RULE_BY_KNOWLEDGE_POINT.get(kp) == rule,
            f"知识点「{kp}」未映射到规则 {rule}（实际 {RULE_BY_KNOWLEDGE_POINT.get(kp)}）",
        )
        grade_entry = grades.get(str(spec["grade"])) or {}
        total += 1
        check(
            kp in (grade_entry.get("grammar") or []),
            f"{spec['grade']} 年级语法基准里没有「{kp}」（config.yaml 与规则表不同步）",
        )
    return total


def check_items(bench: dict, samples: int) -> int:
    """逐规则出题，检查结构与题面质量。"""
    banned = bench["banned_substrings"]
    total = 0
    for rule, spec in bench["rules"].items():
        for seed in range(samples):
            total += 1
            item = make_item(rule, seed)
            tag = f"{rule}#{seed}"
            check(item["answer"] in item["options"], f"{tag}: 标准答案不在选项里 -> {item}")
            check(len(item["options"]) == 4, f"{tag}: 选项数应为 4 -> {item['options']}")
            check(len(set(item["options"])) == 4, f"{tag}: 选项有重复 -> {item['options']}")
            check("___" in item["question"], f"{tag}: 题干没有空位 -> {item['question']}")
            check(item["answer"] in item["explanation"], f"{tag}: 解析没给出答案 -> {item['explanation']}")
            for needle in spec["must_contain"]:
                check(needle in item["question"], f"{tag}: 题干缺少必备片段「{needle}」-> {item['question']}")
            for bad in banned:
                check(bad not in item["question"], f"{tag}: 题干出现禁用搭配「{bad}」-> {item['question']}")
            if spec["needs_verb_frame"]:
                # 题面必须使用该动词登记的补语：否则会产出 wants to school / made with friends
                verb = item["question"].split("(")[1].split(")")[0]
                check(verb in _VERB_FRAMES, f"{tag}: 动词 {verb} 没有登记补语")
                if verb in _VERB_FRAMES:
                    check(
                        _VERB_FRAMES[verb] in item["question"],
                        f"{tag}: 题面未使用 {verb} 的登记补语「{_VERB_FRAMES[verb]}」-> {item['question']}",
                    )
            # 确定性：同 (规则, 种子) 必须得到同一道题，否则 english_verify 无法判题
            check(make_item(rule, seed) == item, f"{tag}: 同种子结果不一致（判题将不可重放）")
    return total


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", type=int, default=200, help="每条规则的抽样题数（默认 200）")
    ap.add_argument("--forms-only", action="store_true", help="只校验词形表与知识点映射")
    args = ap.parse_args()

    bench = json.loads((ROOT / "english-bench.json").read_text(encoding="utf-8"))

    forms = check_forms(bench)
    coverage = check_rule_coverage(bench)
    print(f"词形表：{forms} 条断言  知识点映射：{coverage} 条断言")
    if not args.forms_only:
        items = check_items(bench, args.samples)
        print(f"出题结构：{items} 道题（{len(bench['rules'])} 条规则 × {args.samples} 抽样）")

    if FAILURES:
        print(f"\nFAIL {len(FAILURES)} 项：")
        for f in FAILURES[:60]:
            print("  -", f)
        if len(FAILURES) > 60:
            print(f"  ...（另有 {len(FAILURES) - 60} 项）")
        return 1
    print("\n全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
