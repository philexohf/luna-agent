"""制式教案生成 — 五段式教案模板（教学事务工具箱，v2.18）。

模板为纯数据（学科 × 学段差异项）；生成走服务端单次 LLM 调用
（server 端点注入本模块的 prompt 模板，不经 agent 主循环——无工具链需求）。
"""

SUBJECTS = ("数学", "语文", "英语", "编程", "通用")
STAGES = ("小学", "初中", "高中", "高职")

_SUBJECT_NOTES: dict[str, str] = {
    "数学": "教学过程中需安排例题讲解与课堂练习，重点体现数理逻辑与演算步骤。",
    "语文": "教学过程中需安排朗读、词句品析与表达训练，重点体现语言运用与人文素养。",
    "英语": "教学过程中需安排听说读写的语言实践活动，重点体现交际运用与语境创设。",
    "编程": "教学过程中需安排代码示例与动手实践环节，重点体现程序逻辑与问题分解。",
    "通用": "教学过程中需体现讲练结合，安排课堂互动与即时反馈。",
}


def build_plan_prompt(subject: str, stage: str, topic: str) -> str:
    """组装教案生成提示词：五段式骨架 + 学科差异项 + 课题。"""
    note = _SUBJECT_NOTES.get(subject, _SUBJECT_NOTES["通用"])
    return (
        f"请为「{stage}{subject}」课程《{topic}》生成一份制式教案，严格按以下五段式结构输出 Markdown，"
        "不要增加额外章节：\n\n"
        "# 《{课题}》教案\n\n"
        "## 一、教学目标\n"
        "- 知识与技能：\n"
        "- 过程与方法：\n"
        "- 情感态度与价值观：\n\n"
        "## 二、教学重难点\n"
        "- 教学重点：\n"
        "- 教学难点：\n\n"
        "## 三、教学过程\n"
        "- 导入（5 分钟）：\n"
        "- 新课讲授（20 分钟）：\n"
        "- 课堂练习（10 分钟）：\n"
        "- 小结（5 分钟）：\n\n"
        "## 四、作业布置\n"
        "- 基础作业：\n"
        "- 拓展作业：\n\n"
        "## 五、教学反思\n"
        "- 预设问题与应对：\n"
        "- 课后反思要点：\n\n"
        "要求：目标表述贴合{stage}学段认知水平；{note}\n"
        "内容具体可执行，避免空话套话。"
    )


def wrap_lesson_plan(subject: str, stage: str, topic: str, markdown: str) -> str:
    """规范输出：确保标题与五段结构完整（LLM 输出可能缺标题）。"""
    import re as _re

    text = markdown.strip()
    title = f"# 《{topic}》教案（{stage}{subject}）"
    # 首行若是独立标题行（# 开头且不含五段章节词）→ 与 title 重复，剥离
    first_line = text.split("\n", 1)[0] if text else ""
    if _re.match(r"^#\s+\S", first_line) and not any(
        s in first_line for s in ("一、", "二、", "三、", "四、", "五、", "教学目标")
    ):
        text = text.split("\n", 1)[1].lstrip("\n") if "\n" in text else ""
    sections = ("一、教学目标", "二、教学重难点", "三、教学过程", "四、作业布置", "五、教学反思")
    if not all(_re.search(r"#{1,6}\s*" + _re.escape(s), text) for s in sections):
        return title + "\n\n" + text if text else title + "\n\n（生成结果未包含完整五段式结构，请重试）"
    return title + "\n\n" + text
