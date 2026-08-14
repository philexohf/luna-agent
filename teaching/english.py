"""英语课标出题支持 — 分年级词汇/语法基准 + 参数校验 + 生成指令块。

分工（对齐 chinese_quiz 的「题库程序化、出题靠规范」）：
  - 配置（config.yaml english.grades，与 DEFAULT_CONFIG 同步）是超纲判定唯一依据
  - english_quiz 工具做程序化校验（年级范围 / 知识点超纲 / 参数齐全），
    并返回注入给 LLM 的出题基准块——模型只负责按 english 技能规范生成纯 JSON 题目
"""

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
    return build_instruction_block(grades, grade, textbook, qtype, count, list(kps))
