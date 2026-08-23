"""语文字词 — 受控题库出题/判题（治 LLM 自编题必错）。

LLM 出过「四个选项全对」「判错正确答案」的事故（第 5/7/8 题连续出错）。
数学靠 sympy 程序化出题治好了，语文照搬：题库程序化出题、程序化判题，
模型只是「念题人」——出题不靠模型知识，判题不靠模型判断。
"""

import json
import os
import random
import re
from typing import Any

# 受控语文题库（五年级字词）：程序化出题/判题的权威数据源。
_CHINESE_BANK_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "chinese_words.json")
_CHINESE_KIND_LABEL = {"polyphone": "多音字", "lookalike": "形近字", "idiom": "易错成语"}
_CHINESE_KINDS = tuple(_CHINESE_KIND_LABEL)


def _load_chinese_bank() -> dict[str, Any]:
    """加载受控语文题库；损坏时抛 RuntimeError（由 handler 转为友好提示）。"""
    with open(_CHINESE_BANK_PATH, encoding="utf-8") as f:
        bank = json.load(f)
    items = bank.get("items")
    if not isinstance(items, list) or not items:
        raise RuntimeError("题库为空或格式非法")
    return bank


def _resolve_choice(answer: str, options: list[str]) -> str | None:
    """把学生答案解析为选项原文：支持选项原文或字母（A/B/C/D）。"""
    a = str(answer).strip()
    if len(a) == 1 and a.upper() in "ABCDEFGHIJ":
        idx = ord(a.upper()) - 65
        return options[idx] if 0 <= idx < len(options) else None
    if a in options:
        return a
    return None


# 泄底题掩码（v2.26）：lookalike 的「「川流不息」中第一个字怎么写？」把答案字直接写在
# 题干里——学生照抄即可答对。出题渲染时把答案字挖空为「（）」：`「川（）不息」…`。
# 覆盖「第N个/最后一个字」两种措辞；选择式题（写法正确）与数据不一致时不改动。
_LOOKALIKE_MASK_RE = re.compile(r"「(.+?)」中(第[一二三四五六七八九十\d]+个|最后一个)字怎么写")

_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def mask_lookalike_question(question: str, answer: str) -> str:
    """lookalike 泄底题干挖空：答案字 → □（单字符占位），措辞统一为纯挖空式。

    v2.26 两次修复：
    1. 去掉「第N个字怎么写」措辞——与挖空位置双信息重复；
    2. 占位符用单字符「□」而非全角「（）」——（）占两个字符宽，
       「迫不（）待」的「）」会落在第 4 个字符位，视觉上像"第四个字的空"，
       与答案"及=第三字"产生数位歧义。单字符 □ 数位唯一。
    不匹配/数据不一致时原样返回。
    """
    m = _LOOKALIKE_MASK_RE.search(question or "")
    if not m or not answer:
        return question
    word = m.group(1)
    pos = m.group(2)
    if pos.startswith("第"):
        num = pos[1:-1]
        idx = _CN_NUM.get(num, int(num) - 1 if num.isdigit() else -1) - 1
    else:  # 最后一个
        idx = len(word) - 1
    if not (0 <= idx < len(word)):
        return question
    if word[idx] != answer:
        return question  # 题库数据不一致：不强行挖空
    masked = word[:idx] + "□" + word[idx + 1:]
    return f"「{masked}」中应填哪个字？"


# 进程内已出题 id 集合：避免同一会话反复抽到同一道题
_CHINESE_ASKED: set[str] = set()


def chinese_quiz(args: dict[str, Any]) -> str:
    """从受控题库程序化抽题。返回题干与选项，**不含标准答案**——答案只在 chinese_verify 判定时出现。"""
    kind = str(args.get("kind", "all")).strip() or "all"
    try:
        count = int(args.get("count", 1))
    except (TypeError, ValueError):
        count = 1  # 模型传非法值（如非数字）时钳回默认，不让工具调用报错
    count = max(1, min(count, 5))
    try:
        bank = _load_chinese_bank()
    except (OSError, json.JSONDecodeError, RuntimeError) as e:
        return f"语文题库加载失败: {e}（请将题库文件放到 {os.path.dirname(_CHINESE_BANK_PATH)} 目录）"
    pool = [it for it in bank["items"] if kind == "all" or it.get("kind") == kind]
    if not pool:
        return f"题库中没有该类型题目。可用类型: polyphone（多音字）/ lookalike（形近字）/ idiom（易错成语）/ all"
    avail = [it for it in pool if it["id"] not in _CHINESE_ASKED]
    if not avail:
        _CHINESE_ASKED.clear()
        avail = pool
    picked = random.sample(avail, min(count, len(avail)))
    _CHINESE_ASKED.update(it["id"] for it in picked)
    parts = []
    for it in picked:
        question = mask_lookalike_question(it["question"], it["answer"]) if it.get("kind") == "lookalike" else it["question"]
        parts.append(
            f"[题目 {it['id']} | {_CHINESE_KIND_LABEL.get(it['kind'], it['kind'])}]\n"
            f"{question}\n"
            f"[选项] " + " / ".join(it["options"])
        )
    parts.append(
        "[指令] 一次只出上面一道题。用 ask_user 工具呈现选项让学生点击作答"
        "（选项原样使用，不要改动、不要自己加选项）。"
        "题干也必须原样呈现——不得补全、不得还原完整词语、不得根据选项或你的常识改写题面"
        "（形近字题的空位 □ 是题目设计，禁止替学生把空位填回完整词语）。"
        "学生作答后必须调用 chinese_verify(id='<题目id>', answer='<学生选择>') 判定对错。"
        "严禁自己判定对错，严禁凭记忆补标准答案——你的判定历史上出过错。"
    )
    return "\n\n".join(parts)


def chinese_verify(args: dict[str, Any]) -> str:
    """程序化判题：按题目 id 从题库取标准答案比对，返回判定 + 解析。"""
    qid = str(args.get("id", "")).strip()
    answer = str(args.get("answer", "")).strip()
    if not qid:
        return "参数错误: 缺少 id（题目编号）"
    if not answer:
        return "参数错误: 缺少 answer（学生的选择）"
    try:
        bank = _load_chinese_bank()
    except (OSError, json.JSONDecodeError, RuntimeError) as e:
        return f"语文题库加载失败: {e}（请将题库文件放到 {os.path.dirname(_CHINESE_BANK_PATH)} 目录）"
    item = next((it for it in bank["items"] if it["id"] == qid), None)
    if item is None:
        return f"未找到题目 {qid}。请核对 id（如 poly-001），或重新用 chinese_quiz 出题。"
    resolved = _resolve_choice(answer, item["options"])
    if resolved is None:
        return f"无法识别学生答案「{answer}」。请传入选项原文或字母（A/B/C/D）。"
    correct = resolved == item["answer"]
    verdict = "正确" if correct else "错误"
    tail = (
        "[指令] 表扬学生（一句话），把解析讲给学生听，然后用 chinese_quiz 继续出下一题。"
        if correct
        else "[指令] 先把解析讲给学生听；然后调用 memory_save 沉淀错题："
             "topic='quiz-wrong-语文-<知识点>'，content 记录题目、标准答案与解析。之后可继续出题。"
    )
    return f"[判定] {verdict}\n[标准答案] {item['answer']}\n[解析] {item['explanation']}\n{tail}"
