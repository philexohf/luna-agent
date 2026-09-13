"""英语课标出题支持 — 分年级词汇/语法基准 + 参数校验 + 生成指令块。

分工（对齐 chinese_quiz 的「题库程序化、出题靠规范」）：
  - 配置（config.yaml english.grades，与 DEFAULT_CONFIG 同步）是超纲判定唯一依据
  - english_quiz 工具做程序化校验（年级范围 / 知识点超纲 / 参数齐全），
    并返回注入给 LLM 的出题基准块——模型只负责按 english 技能规范生成纯 JSON 题目
"""

import random
import re
from typing import Any

GRADE_MIN = 3
GRADE_MAX = 6
QUESTION_TYPES = ("single_choice", "fill_blank", "reading_comprehension")

READING_WORD_LIMITS = {3: "30-50", 4: "50-80", 5: "80-120", 6: "80-120"}


def _grade_entry(grades: dict, grade: int) -> dict | None:
    return (grades or {}).get(str(grade)) or (grades or {}).get(grade)


def validate_request(grades: dict, grade: int, knowledge_points: list[str]) -> str | None:
    """参数校验。返回 warning 文本；合法返回 None。"""
    if grade not in range(GRADE_MIN, GRADE_MAX + 1):
        return f"年级参数需为 {GRADE_MIN}-{GRADE_MAX}"
    if not knowledge_points:
        return "参数不全，请提供年级、题型、知识点"
    entry = _grade_entry(grades, grade)
    if entry is None:
        return f"配置缺少 {grade} 年级的课标基准（english.grades.{grade}）"
    allowed_grammar = {g for g in (entry.get("grammar") or [])}
    for kp in knowledge_points:
        if kp not in allowed_grammar:
            return f"该知识点超出小学英语范围: {kp}（{grade} 年级语法范围: {'、'.join(sorted(allowed_grammar))}）"
    return None


def build_instruction_block(
    grades: dict,
    grade: int,
    textbook_version: str = "人教版",
    question_type: str = "single_choice",
    count: int = 5,
    knowledge_points: list[str] | None = None,
) -> str:
    """组装给 LLM 的出题基准块（english_quiz 工具返回值）。"""
    entry = _grade_entry(grades, grade) or {}
    vocab = "、".join(entry.get("vocab") or ["（见 english 技能分年级词汇表）"])
    grammar = "、".join(entry.get("grammar") or [])
    kps = "、".join(knowledge_points or [])
    reading_limit = READING_WORD_LIMITS.get(grade, "80-120")
    return (
        "[english-quiz] 出题参数与课标基准（以下为准，不得偏离）\n"
        f"- 年级: {grade} | 教材: {textbook_version} | 题型: {question_type} | 题量: {count}\n"
        f"- 知识点: {kps}\n"
        f"- 本年级词汇基准: {vocab}（可含更低年级词汇，严禁超纲）\n"
        f"- 本年级语法基准: {grammar}\n"
        f"- 阅读理解词数限制: {reading_limit} 词（3年级30-50 / 4年级50-80 / 5-6年级80-120）\n"
        "请按 english 技能规范生成纯 JSON 题目：只输出 JSON 对象，不要 markdown 标记、不要多余文字；"
        "选项只写目标语言本身，禁止附加同义注释（泄底禁令）；题干句子简短，语境贴近校园/家庭/动物/饮食/日常。"
    )


def english_quiz_handler(grades: dict, args: dict[str, Any]) -> str:
    """english_quiz 工具 handler（程序化校验 + 返回出题基准块）。

    与 core 解耦：grades 由调用方（make_tools）注入，本模块不读配置。
    """
    try:
        grade = int(args.get("grade", 0))
    except (TypeError, ValueError):
        return "参数错误: grade 必须是 3-6 的整数"
    kps = args.get("knowledge_points", [])
    if isinstance(kps, str):
        kps = [kps]
    warning = validate_request(grades, grade, list(kps or []))
    if warning:
        return f"[english-quiz] 参数校验未通过: {warning}"
    textbook = str(args.get("textbook_version", "人教版") or "人教版").strip()
    qtype = str(args.get("question_type", "single_choice") or "single_choice").strip()
    if qtype not in QUESTION_TYPES:
        return f"参数错误: question_type 仅支持 {' / '.join(QUESTION_TYPES)}"
    try:
        count = int(args.get("count", 5))
    except (TypeError, ValueError):
        count = 5
    count = max(1, min(count, 10))
    kp_list = list(kps)
    # 优先程序化出题（真值来自构造过程）；题型/知识点落在规则表外时回落基准块。
    # 回落不是"失败"——它意味着这一题仍要由模型生成，可靠性等级不同，故两条路
    # 的输出首行都写明来源，避免把 LLM 生成题误当成程序题。
    programmatic = english_quiz_programmatic(grades, grade, textbook, qtype, count, kp_list)
    if programmatic is not None:
        return programmatic
    return build_instruction_block(grades, grade, textbook, qtype, count, kp_list)


# ═══════════════════════════════════════════════════════════════════════
# 规则变换型出题（零题库真值）—— 2026-09-14
# ═══════════════════════════════════════════════════════════════════════
# 问题：原先 english_quiz 只返回「基准块」，题目与答案仍由 LLM 生成、LLM 判分，
# 等于自产自销。英语没有可用题库（课标 505 词表也不含词性/释义），
# 所以真值只能来自**构造过程**：
#
#     真值 = 变换规则 + 有限例外表
#
# 可推导的走规则，不可推导的走穷举表：
#   - 名词复数：+s / +es / y→ies 可推导；child→children 不可推导 → 表
#   - 动词三单：+s / +es / y→ies 可推导；have→has、go→goes 不可推导 → 表
#   - 动词过去式：+d / +ed / y→ied 可推导；go→went 不可推导 → 表
#   - 现在进行时：+ing / 去 e / ie→ying 可推导；
#     **重读闭音节双写无法从拼写推出**（run→running 但 listen→listening，
#     区别只在重音）→ 必须穷举 `DOUBLING_VERBS`。这是本模块最易写错的一处。
#   - 比较级/最高级：+er / +r / y→ier 可推导；good→better、多音节 more+ → 表
#
# 干扰项同样程序化：取「学生真会犯的错形」（childs / is runing / more heavy），
# 而不是随机词——既治掉 english.md 里最痛的「干扰项离谱/泄底」，
# 又让错项本身带教学价值。
#
# 判题**无状态**：id 形如 `eng-<rule>-<seed>`，english_verify 用同一 seed 重放
# 生成器即得同一道题 —— 进程重启、跨多轮对话都还能判，不依赖内存里的登记表
# （chinese_verify 靠磁盘题库，这里靠可重放的构造过程，是同一思路的两种落地）。

ENTRY_SEED_MAX = 10**9

# ---- 例外表（不可从拼写推导，必须穷举）----

# 不规则复数。前 6 个直接来自课标附录 3 的括号标注（child/foot/man/mouse/sheep/woman），
# 其余为小学常见词。
IRREGULAR_PLURALS: dict[str, str] = {
    "child": "children",
    "foot": "feet",
    "man": "men",
    "mouse": "mice",
    "woman": "women",
    "tooth": "teeth",
    "goose": "geese",
    "person": "people",
    "knife": "knives",
    "leaf": "leaves",
}

# 不规则动词过去式。刻意不收 read/put/cut/let —— 它们过去式与原型同形，
# 做成「填过去式」题面会出现两个正确答案（歧义题）。
IRREGULAR_VERB_PAST: dict[str, str] = {
    "go": "went",
    "do": "did",
    "have": "had",
    "see": "saw",
    "eat": "ate",
    "drink": "drank",
    "come": "came",
    "run": "ran",
    "swim": "swam",
    "sing": "sang",
    "take": "took",
    "make": "made",
    "get": "got",
    "give": "gave",
    "write": "wrote",
    "buy": "bought",
    "teach": "taught",
    "fly": "flew",
    "say": "said",
    "sit": "sat",
    "draw": "drew",
    "fall": "fell",
    "find": "found",
    "ride": "rode",
    "speak": "spoke",
    "sleep": "slept",
    "know": "knew",
    "leave": "left",
    "meet": "met",
    "begin": "began",
    "hear": "heard",
}

# 不规则第三人称单数
IRREGULAR_VERB_THIRD: dict[str, str] = {"be": "is", "have": "has", "do": "does", "go": "goes"}

# 不规则比较级/最高级（good 等）
IRREGULAR_DEGREES: dict[str, tuple[str, str]] = {
    "good": ("better", "best"),
    "bad": ("worse", "worst"),
    "many": ("more", "most"),
    "much": ("more", "most"),
    "far": ("farther", "farthest"),
    "little": ("less", "least"),
}

# 重读闭音节、需双写末尾辅音的动词与形容词 —— 穷举，不做拼写推断
DOUBLING_VERBS: frozenset[str] = frozenset(
    {"run", "swim", "sit", "get", "begin", "stop", "shop", "plan", "cut", "put", "win", "hit", "drop", "skip"}
)
DOUBLING_ADJECTIVES: frozenset[str] = frozenset({"big", "hot", "thin", "fat", "wet", "sad", "red", "fit"})

# 多音节形容词：比较级用 more/most。按长度猜不可靠（quiet 是 5 字母却可 quieter），
# 故也穷举。
LONG_ADJECTIVES: frozenset[str] = frozenset(
    {
        "beautiful",
        "interesting",
        "expensive",
        "difficult",
        "important",
        "delicious",
        "popular",
        "careful",
        "excited",
        "wonderful",
        "comfortable",
        "dangerous",
    }
)

_VOWELS_CHARS = "aeiou"


# ---- 变换规则（可推导部分）----


def _ends_with_consonant_y(word: str) -> bool:
    return word.endswith("y") and len(word) >= 2 and word[-2] not in _VOWELS_CHARS


def plural_of(noun: str) -> str:
    """名词 → 复数。查表优先，再套规则（与教材的「加 s / 加 es / y 变 i 加 es」一致）。"""
    if noun in IRREGULAR_PLURALS:
        return IRREGULAR_PLURALS[noun]
    if noun.endswith(("s", "x", "ch", "sh")):
        return noun + "es"
    if _ends_with_consonant_y(noun):
        return noun[:-1] + "ies"
    return noun + "s"


def third_person_of(verb: str) -> str:
    """动词 → 第三人称单数。"""
    if verb in IRREGULAR_VERB_THIRD:
        return IRREGULAR_VERB_THIRD[verb]
    if verb.endswith(("s", "x", "ch", "sh", "o")):
        return verb + "es"
    if _ends_with_consonant_y(verb):
        return verb[:-1] + "ies"
    return verb + "s"


def past_tense_of(verb: str) -> str:
    """动词 → 过去式。规则后缀：+d / y→ied / 双写 +ed / +ed。"""
    if verb in IRREGULAR_VERB_PAST:
        return IRREGULAR_VERB_PAST[verb]
    if verb.endswith("e"):
        return verb + "d"
    if _ends_with_consonant_y(verb):
        return verb[:-1] + "ied"
    if verb in DOUBLING_VERBS:
        return verb + verb[-1] + "ed"
    return verb + "ed"


def present_participle_of(verb: str) -> str:
    """动词 → 现在分词（-ing 形式）。"""
    if verb.endswith("ie"):
        return verb[:-2] + "ying"
    if verb.endswith("e") and not verb.endswith(("ee", "oe", "ye")):
        return verb[:-1] + "ing"
    if verb in DOUBLING_VERBS:
        return verb + verb[-1] + "ing"
    return verb + "ing"


def degrees_of(adjective: str) -> tuple[str, str]:
    """形容词 → (比较级, 最高级)。"""
    if adjective in IRREGULAR_DEGREES:
        return IRREGULAR_DEGREES[adjective]
    if adjective in LONG_ADJECTIVES:
        return f"more {adjective}", f"most {adjective}"
    if adjective in DOUBLING_ADJECTIVES:
        return adjective + adjective[-1] + "er", adjective + adjective[-1] + "est"
    if adjective.endswith("e"):
        return adjective + "r", adjective + "st"
    if _ends_with_consonant_y(adjective):
        return adjective[:-1] + "ier", adjective[:-1] + "iest"
    return adjective + "er", adjective + "est"


# ---- 词池与句型框架 ----
# 动词/形容词都不是裸池子，而是与**自然补语成对登记**。
# 首版曾用通用动词池去套固定句型，产出 The girl wants to school /
# My sister made with friends / My bag is later than yours 这类题面 ——
# 对学英语的孩子，**错句比错答案更糟**（会被当成正确用法记住）。
# 故此处刻意让「词 + 搭配」绑死，句型随分组选取（2026-09-14 修正）。

# 名词池（复数题用；补语固定在 in the park 类地点短语，与名词无关）
_REGULAR_NOUNS: tuple[str, ...] = (
    "book", "pen", "bag", "cat", "dog", "apple", "egg", "bus", "box", "watch",
    "class", "city", "baby", "story", "family", "day", "boy", "key", "photo", "school",
)

# 动词 → 自然补语。补语须同时适配：一般现在时三单 / 一般过去时 / will 将来 /
# 现在进行时 / can 情态动词 —— 五种句型共用同一张表，故补语里不含时间状语
# （时间词由各句型自己加），也不含只能用在某一种时态里的搭配。
_VERB_FRAMES: dict[str, str] = {
    "play": "football in the park",
    "watch": "TV at home",
    "study": "English in the classroom",
    "help": "my mother at home",
    "clean": "the classroom",
    "visit": "the museum",
    "walk": "to school",
    "talk": "with friends",
    "open": "the window",
    "listen": "to music",
    "dance": "with friends",
    "run": "on the playground",
    "swim": "in the river",
    "sit": "under the tree",
    "go": "to school",
    "come": "to my home",
    "see": "a film",
    "eat": "an apple",
    "drink": "milk",
    "take": "a photo",
    "make": "a cake",
    "get": "a new book",
    "give": "me a pen",
    "write": "a letter",
    "buy": "a gift",
    "teach": "English",
    "fly": "a kite",
    "say": "hello",
    "draw": "a picture",
    "find": "a key",
    "ride": "a bike",
    "speak": "English",
    "sleep": "at nine",
    "know": "the answer",
    "leave": "home",
    "meet": "my friend",
    "begin": "the class",
    "hear": "a song",
}

# 状态动词不出「现在进行时 / can」题（is knowing / can know 不成立）
_STATIVE_VERBS: frozenset[str] = frozenset({"know", "hear", "see"})
_MOTION_OR_ACTION_VERBS: tuple[str, ...] = tuple(v for v in _VERB_FRAMES if v not in _STATIVE_VERBS)

# 形容词按「修饰对象」分组：物属性与 schoolbag 搭，人属性与 Tom/brother 搭。
# 混用会产出 My bag is later than yours / Tom is the latest boy 这类
# **语义错误**的题面（later/latest 意为"后来/最新"）。late 因此整词剔除。
_ADJ_OBJECT: tuple[str, ...] = (
    "big", "small", "new", "old", "heavy", "nice", "clean", "cheap", "expensive", "beautiful",
)
_ADJ_PERSON: tuple[str, ...] = (
    "tall", "short", "young", "strong", "thin", "fat", "happy", "busy", "fast", "careful",
)
_ADJ_FRAMES: dict[str, tuple[tuple[str, ...], str, str]] = {
    "object": (
        _ADJ_OBJECT,
        "My schoolbag is ___ ({a}) than yours.",
        "This is the ___ ({a}) bag in the shop.",
    ),
    "person": (
        _ADJ_PERSON,
        "Tom is ___ ({a}) than his brother.",
        "Tom is the ___ ({a}) boy in our class.",
    ),
}

_SUBJECT_THIRD: tuple[str, ...] = ("The boy", "My father", "She", "Tom", "My sister", "The girl")
_SUBJECT_PLURAL: tuple[str, ...] = ("They", "We", "The children", "Tom and I", "You", "My friends")

# be 动词题：主语与表语必须同数（否则 The boys ___ a student 自相矛盾）
_BE_SENTENCES: tuple[tuple[str, str, str], ...] = (
    ("I", "am", "a student"),
    ("She", "is", "a student"),
    ("Tom", "is", "a student"),
    ("My mother", "is", "a teacher"),
    ("We", "are", "students"),
    ("They", "are", "students"),
    ("You", "are", "a student"),
    ("The boys", "are", "students"),
)

# 复数题的补语必须对**任何**名词都成立：首版用 at school / in my bag 之类具体地点，
# 会产出 "There are 6 apples at school"（地点与可数物不搭）、"There are 5 leaves in my bag"（不通）。
# in the picture 是教材标准句式，且与名词无关。
_PLURAL_PLACE = "in the picture"


def _all_plurals() -> list[str]:
    return [plural_of(n) for n in _REGULAR_NOUNS] + list(IRREGULAR_PLURALS.values())


def _all_third_persons() -> list[str]:
    return [third_person_of(v) for v in _VERB_FRAMES] + list(IRREGULAR_VERB_THIRD.values())


def _all_past_forms() -> list[str]:
    return [past_tense_of(v) for v in _VERB_FRAMES] + list(IRREGULAR_VERB_PAST.values())


def _fill_distractors(rng, correct: str, primary: list[str], extras: list[str], need: int = 3) -> list[str]:
    """挑干扰项：先用「同类错形」，不足再用同表其他词形补足，始终去重、排除正确答案。"""
    out: list[str] = []
    for cand in primary:
        if cand and cand != correct and cand not in out:
            out.append(cand)
    guard = 0
    while len(out) < need and guard < 100:
        guard += 1
        cand = rng.choice(extras)
        if cand and cand != correct and cand not in out:
            out.append(cand)
    return out[:need]


def _assemble(rng, question: str, correct: str, distractors: list[str], explanation: str) -> dict[str, Any]:
    """正确答案 + 干扰项 → 打乱成 4 个选项（正确答案必须逐字在选项里）。"""
    options = [correct] + distractors
    rng.shuffle(options)
    return {"question": question, "answer": correct, "options": options, "explanation": explanation}


# ---- 各规则的出题器 ----


def _item_plural(rng) -> dict[str, Any]:
    noun = rng.choice(_REGULAR_NOUNS + tuple(IRREGULAR_PLURALS))
    n = rng.choice([2, 3, 4, 5, 6, 8, 10])
    correct = plural_of(noun)
    if noun in IRREGULAR_PLURALS:
        rule_note = f"**不规则变化**：{noun} → {correct}（需单独记忆）"
    elif noun.endswith(("s", "x", "ch", "sh")):
        rule_note = "规则：以 s/x/ch/sh 结尾加 -es"
    elif _ends_with_consonant_y(noun):
        rule_note = "规则：辅音字母 + y 结尾，变 y 为 i 再加 -es"
    else:
        rule_note = "规则：一般直接加 -s"
    question = f"There are {n} ___ ({noun}) {_PLURAL_PLACE}."
    return _assemble(
        rng,
        question,
        correct,
        _fill_distractors(rng, correct, [noun, noun + "s"], _all_plurals()),
        f"括号里给的是单数 {noun}，句中数量是 {n}（复数），要用复数形式 {correct}。{rule_note}。",
    )


def _item_be_verb(rng) -> dict[str, Any]:
    subject, correct, complement = rng.choice(_BE_SENTENCES)
    question = f"{subject} ___ {complement}."
    return _assemble(
        rng,
        question,
        correct,
        _fill_distractors(rng, correct, ["am", "is", "are"], ["be"]),
        f"主语是 {subject}。口诀：I 用 am，he/she/it 与单个的人或物用 is，"
        f"we/you/they 与复数用 are —— 所以这里用 {correct}。",
    )


def _item_third_person(rng) -> dict[str, Any]:
    verb = rng.choice(tuple(_VERB_FRAMES))
    subject = rng.choice(_SUBJECT_THIRD)
    correct = third_person_of(verb)
    if verb in IRREGULAR_VERB_THIRD:
        rule_note = f"**不规则变化**：{verb} → {correct}（需单独记忆）"
    elif verb.endswith(("s", "x", "ch", "sh", "o")):
        rule_note = "规则：以 s/x/ch/sh/o 结尾加 -es"
    elif _ends_with_consonant_y(verb):
        rule_note = "规则：辅音字母 + y 结尾，变 y 为 i 再加 -es"
    else:
        rule_note = "规则：一般直接加 -s"
    question = f"{subject} ___ ({verb}) {_VERB_FRAMES[verb]} every day."
    return _assemble(
        rng,
        question,
        correct,
        _fill_distractors(rng, correct, [verb, past_tense_of(verb), present_participle_of(verb)], _all_third_persons()),
        f"every day 表示经常发生，用一般现在时；主语 {subject} 是第三人称单数，"
        f"动词要用三单形式 {correct}。{rule_note}。",
    )


def _item_can_modal(rng) -> dict[str, Any]:
    verb = rng.choice(_MOTION_OR_ACTION_VERBS)
    subject = rng.choice(_SUBJECT_THIRD)
    question = f"{subject} can ___ ({verb}) {_VERB_FRAMES[verb]}."
    return _assemble(
        rng,
        question,
        verb,
        _fill_distractors(
            rng, verb, [third_person_of(verb), present_participle_of(verb), past_tense_of(verb)], _all_third_persons()
        ),
        f"can 是情态动词，后面必须跟动词原形，所以填 {verb}。"
        f"注意：不能因为主语是第三人称单数就加 -s（错例：can {third_person_of(verb)}）。",
    )


def _item_past_tense(rng) -> dict[str, Any]:
    verb = rng.choice(tuple(_VERB_FRAMES))
    correct = past_tense_of(verb)
    subject = rng.choice(("I", "We", "He", "She", "They", "Tom", "My sister"))
    time_word = rng.choice(("Yesterday", "Last week", "Last Sunday", "Two days ago"))
    if verb in IRREGULAR_VERB_PAST:
        rule_note = f"**不规则变化**：{verb} → {correct}（需单独记忆）"
    elif verb.endswith("e"):
        rule_note = "规则：以 e 结尾直接加 -d"
    elif _ends_with_consonant_y(verb):
        rule_note = "规则：辅音字母 + y 结尾，变 y 为 i 再加 -ed"
    elif verb in DOUBLING_VERBS:
        rule_note = "规则：重读闭音节，双写末尾辅音字母再加 -ed"
    else:
        rule_note = "规则：一般直接加 -ed"
    question = f"{time_word}, {subject} ___ ({verb}) {_VERB_FRAMES[verb]}."
    return _assemble(
        rng,
        question,
        correct,
        _fill_distractors(rng, correct, [verb, third_person_of(verb), present_participle_of(verb)], _all_past_forms()),
        f"{time_word} 是过去的时间状语，用一般过去时，动词要用过去式 {correct}。{rule_note}。",
    )


def _item_will_future(rng) -> dict[str, Any]:
    verb = rng.choice(tuple(_VERB_FRAMES))
    subject = rng.choice(("I", "We", "He", "She", "They", "Tom", "My parents"))
    time_word = rng.choice(("Tomorrow", "Next week", "Next Sunday", "This evening"))
    correct = f"will {verb}"
    question = f"{time_word}, {subject} ___ ({verb}) {_VERB_FRAMES[verb]}."
    return _assemble(
        rng,
        question,
        correct,
        _fill_distractors(
            rng, correct, [verb, third_person_of(verb), past_tense_of(verb)], [f"will {v}" for v in _VERB_FRAMES]
        ),
        f"{time_word} 是将来时间，用一般将来时 will + 动词原形，所以填 {correct}。"
        f"注意：will 后面动词用原形，不加 -s、也不变过去式（错例：will {third_person_of(verb)}）。",
    )


def _item_present_continuous(rng) -> dict[str, Any]:
    verb = rng.choice(_MOTION_OR_ACTION_VERBS)
    subject, be = rng.choice(
        (("The boy", "is"), ("She", "is"), ("I", "am"), ("They", "are"), ("We", "are"), ("Tom", "is"))
    )
    correct = f"{be} {present_participle_of(verb)}"
    question = f"Look! {subject} ___ ({verb}) {_VERB_FRAMES[verb]}."
    if verb.endswith("ie"):
        rule_note = "规则：以 ie 结尾，变 ie 为 y 再加 -ing"
    elif verb.endswith("e") and not verb.endswith(("ee", "oe", "ye")):
        rule_note = "规则：以不发音的 e 结尾，去掉 e 再加 -ing"
    elif verb in DOUBLING_VERBS:
        rule_note = "规则：重读闭音节，双写末尾辅音字母再加 -ing"
    else:
        rule_note = "规则：一般直接加 -ing"
    # 「漏双写」是最典型的错误（is runing），故放在第一个干扰位
    primary = [f"{be} {verb}ing", third_person_of(verb), f"{be} {verb}", f"{be} {past_tense_of(verb)}"]
    return _assemble(
        rng,
        question,
        correct,
        _fill_distractors(rng, correct, primary, _all_third_persons()),
        f"Look! 提示动作正在发生，用现在进行时：be 动词 + 动词 -ing。主语 {subject} 用 {be}；"
        f"{verb} 的 -ing 形式是 {present_participle_of(verb)}，所以填 {correct}。{rule_note}。",
    )


def _item_comparative(rng) -> dict[str, Any]:
    group = "object" if rng.random() < 0.5 else "person"
    pool, comparative_frame, superlative_frame = _ADJ_FRAMES[group]
    adjective = rng.choice(pool)
    comparative, superlative = degrees_of(adjective)
    if adjective in IRREGULAR_DEGREES:
        rule_note = f"**不规则变化**：{adjective} → {comparative}（需单独记忆）"
    elif adjective in LONG_ADJECTIVES:
        rule_note = "规则：多音节形容词，比较级用 more + 原级"
    elif adjective in DOUBLING_ADJECTIVES:
        rule_note = "规则：重读闭音节，双写末尾辅音字母再加 -er"
    elif adjective.endswith("e"):
        rule_note = "规则：以 e 结尾直接加 -r"
    elif _ends_with_consonant_y(adjective):
        rule_note = "规则：辅音字母 + y 结尾，变 y 为 i 再加 -er"
    else:
        rule_note = "规则：一般直接加 -er"

    if rng.random() < 0.5:
        correct = comparative
        question = comparative_frame.format(a=adjective)
        distractors = _fill_distractors(
            rng, correct, _comparative_error_forms(adjective), [degrees_of(a)[0] for a in pool]
        )
        explanation = (
            f"句中有 than，是两者比较，用比较级 {correct}（原级 {adjective}）。{rule_note}。"
            f"注意：比较级前面不加 the，也不该用最高级 {superlative}。"
        )
    else:
        correct = superlative
        question = superlative_frame.format(a=adjective)
        distractors = _fill_distractors(
            rng, correct, _superlative_error_forms(adjective), [degrees_of(a)[1] for a in pool]
        )
        explanation = (
            f"the + 最高级 + in/of 范围，三者以上比较用最高级 {correct}（原级 {adjective}）。{rule_note}。"
            f"注意：最高级前要有 the；两者比较请用比较级 {comparative}。"
        )
    return _assemble(rng, question, correct, distractors, explanation)


def _comparative_error_forms(adjective: str) -> list[str]:
    """比较级的典型错形，按教学价值排序（最该被排除的错形放前面）。

    `tall → taller` 这类规则形本身等于正确答案，会在 _fill_distractors 里被剔除，
    所以这里不必分情况。
    """
    return [adjective + "er", f"more {adjective}", adjective + "est", f"most {adjective}"]


def _superlative_error_forms(adjective: str) -> list[str]:
    return [adjective + "est", f"most {adjective}", f"more {adjective}", adjective + "er"]


_RULE_GENERATORS = {
    "plural": _item_plural,
    "be_verb": _item_be_verb,
    "third_person": _item_third_person,
    "can_modal": _item_can_modal,
    "past_tense": _item_past_tense,
    "will_future": _item_will_future,
    "present_continuous": _item_present_continuous,
    "comparative": _item_comparative,
}

# 知识点名 → 规则 id。键必须与 config.yaml english.grades.{3,4,5,6}.grammar 逐字一致，
# 否则 validate_request 会先判「超纲」，规则永远走不到。
RULE_BY_KNOWLEDGE_POINT: dict[str, str] = {
    "名词单复数基础": "plural",
    "be动词am/is/are": "be_verb",
    "一般现在时": "third_person",
    "can情态动词": "can_modal",
    "一般过去时": "past_tense",
    "一般将来时will": "will_future",
    "现在进行时": "present_continuous",
    "比较级最高级": "comparative",
}
_KNOWLEDGE_POINT_BY_RULE = {v: k for k, v in RULE_BY_KNOWLEDGE_POINT.items()}

_ITEM_ID_RE = re.compile(r"^eng-([a-z_]+)-(\d{1,10})$")


def make_item(rule: str, seed: int) -> dict[str, Any]:
    """按 (规则, 种子) 确定性地生成一道题 —— 同 key 必得同题，判题因此无需状态。"""
    gen = _RULE_GENERATORS.get(rule)
    if gen is None:
        raise ValueError(f"未知规则: {rule}（可选 {'/'.join(_RULE_GENERATORS)}）")
    item = gen(random.Random(seed))
    item["id"] = f"eng-{rule}-{seed}"
    item["rule"] = rule
    item["knowledge_point"] = _KNOWLEDGE_POINT_BY_RULE.get(rule, rule)
    return item


def parse_item_id(item_id: str) -> tuple[str, int] | None:
    m = _ITEM_ID_RE.match(item_id.strip())
    if not m:
        return None
    return m.group(1), int(m.group(2))


def _resolve_choice(answer: str, options: list[str]) -> str | None:
    """把学生答案解析为选项原文：支持选项原文或字母（A/B/C/D）。

    与 chinese.py 的同名 helper 同构（那边面向题库，这边面向可重放的生成器），
    刻意各自实现：教学模块之间不互相依赖私有函数。
    """
    a = str(answer).strip()
    if len(a) == 1 and a.upper() in "ABCDEFGHIJ":
        idx = ord(a.upper()) - 65
        return options[idx] if 0 <= idx < len(options) else None
    if a in options:
        return a
    return None


def english_verify(args: dict[str, Any]) -> str:
    """程序化判题：由 id 重放生成器得到标准答案再比对。模型只负责讲解。"""
    item_id = str(args.get("id", "")).strip()
    answer = str(args.get("answer", "")).strip()
    if not item_id:
        return "参数错误: 缺少 id（题目编号，形如 eng-past_tense-123456）"
    if not answer:
        return "参数错误: 缺少 answer（学生的选择）"
    parsed = parse_item_id(item_id)
    if parsed is None:
        return f"无法识别题目 id「{item_id}」。请使用 english_quiz 返回的 id 原值。"
    rule, seed = parsed
    try:
        item = make_item(rule, seed)
    except ValueError as e:
        return f"判题失败: {e}"
    resolved = _resolve_choice(answer, item["options"])
    if resolved is None:
        return f"无法识别学生答案「{answer}」。请传入选项原文或字母（A/B/C/D）。"
    correct = resolved == item["answer"]
    verdict = "正确" if correct else "错误"
    tail = (
        "[指令] 表扬学生（一句话），把解析讲给学生听，然后用 english_quiz 继续出下一题。"
        if correct
        else "[指令] 先把解析讲给学生听；然后调用 memory_save 沉淀错题："
        f"topic='quiz-wrong-英语-{item['knowledge_point']}'，content 记录题目、标准答案与解析。之后可继续出题。"
    )
    return (
        f"[判定] {verdict}\n"
        f"[题目] {item['question']}\n"
        f"[标准答案] {item['answer']}\n"
        f"[解析] {item['explanation']}\n"
        f"{tail}"
    )


def render_programmatic_block(
    grades: dict,
    grade: int,
    textbook_version: str,
    question_type: str,
    count: int,
    knowledge_points: list[str],
    items: list[dict[str, Any]],
) -> str:
    """把程序生成的题目渲染成工具返回值（含基准信息 + 判题指令）。"""
    entry = _grade_entry(grades, grade) or {}
    vocab = "、".join(entry.get("vocab") or [])
    header = [
        "[english-quiz] 程序化出题（题目与答案均由程序生成，**禁止改写题干与选项**）",
        f"- 年级: {grade} | 教材: {textbook_version} | 题型: {question_type} | 题量: {len(items)}",
        f"- 知识点: {'、'.join(knowledge_points)}",
        f"- 本年级词汇基准: {vocab}（可含更低年级词汇）",
        f"- 阅读理解词数限制: {READING_WORD_LIMITS.get(grade, '80-120')} 词",
        "- 干扰项是程序生成的**常见错误形式**（如 is runing / more heavy / childs），带有教学意图，不要替换。",
    ]
    body = []
    for it in items:
        body.append(
            f"[题目 {it['id']} | {it['knowledge_point']}]\n"
            f"{it['question']}\n"
            f"[选项] " + " / ".join(it["options"])
        )
    body.append(
        "[指令] 一次只出上面一道题。用 ask_user 工具呈现选项让学生点击作答"
        "（选项原样使用，不要改动、不要增删、不要按字母顺序重排）。"
        "题干也必须原样呈现——不得补全空格、不得剧透答案。"
        "学生作答后必须调用 english_verify(id='<题目id>', answer='<学生选择>') 判定对错；"
        "严禁自己判定，严禁凭记忆补标准答案——这道题的标准答案只存在于程序里。"
    )
    return "\n".join(header) + "\n\n" + "\n\n".join(body)


def english_quiz_programmatic(
    grades: dict, grade: int, textbook_version: str, question_type: str, count: int, knowledge_points: list[str]
) -> str | None:
    """能满足「程序化出题」时返回题目块；题型/知识点不匹配时返回 None（调用方回落到基准块）。"""
    if question_type not in ("single_choice", "fill_blank"):
        return None
    rules = [RULE_BY_KNOWLEDGE_POINT[kp] for kp in knowledge_points if kp in RULE_BY_KNOWLEDGE_POINT]
    if not rules:
        return None
    items = [make_item(rules[i % len(rules)], random.randrange(1, ENTRY_SEED_MAX)) for i in range(count)]
    return render_programmatic_block(grades, grade, textbook_version, question_type, count, knowledge_points, items)
