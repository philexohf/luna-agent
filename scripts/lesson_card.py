#!/usr/bin/env python3
"""老师备课卡 → 教学链路 YAML（确定性转换器）。

为什么需要它
------------
老师只该填一张中文备课卡（`docs/老师备课卡.md`），不该碰 YAML。但系统认的是链路 YAML，
中间这一步若交给模型做，就可能漏掉三条硬规则 —— 而那三条各自有实测血案（2026-08-19）：

  · `quiz` 步不绑 `tool:ask_user` → 模型说句"你觉得呢"就算完成，**整课零提问**
  · `tool:` 完成步不写 `on_fail`  → 模型不配合时**整课提前终止**
  · 备课步用默认 `text` 完成       → 模型"先问学生、等回复"的空转（**加 prompt 无效**）

本脚本用**固定骨架 + 填槽**生成，三条规则**由构造保证**，不依赖任何模型的自觉；
生成后自检两层：**结构**（`parse_chain` + 三条规则）与**渲染文本**（回读 `yaml.safe_load`），
任一层不过就不落盘 —— dict 合法而文本解析不了，是最容易漏掉的那种失败。

备课卡的填写契约（脚本只认这些）
--------------------------------
- 按 `## ` 标题分节；**★ 的是必填**。
- 每节里，**这些行一律忽略**：空行、`>` 引用（例子）、`*` 斜体（提示）、``` 围栏、
  `<!--` HTML 注释、`（` 开头的行（占位说明）。
- 必填四节：`课名` / `必讲要点` / `必须记住的一句话` / `考一道选择题`（可重复，多题就多写几节）。
- 必讲要点：`1.` ~ `5.` 编号行，**≥3 条**；内容为「想加才写」的占位忽略。
- 考一道选择题：题干 / A–D / 正确答案 / 学生最可能怎么错（多题就写多节）。

落盘前自检两层：结构（`parse_chain` + 三条规则）与渲染文本（回读 `yaml.safe_load`），不过就不写。

用法
----
    python scripts/lesson_card.py 卡片.md --id binary-search-boundary
    python scripts/lesson_card.py 卡片.md --id demo --print          # 只打印，不落盘
    python scripts/lesson_card.py 卡片.md --id demo --out data/chains --force

退出码：0 成功；1 卡片不合规 / 自检不过。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luna_agent.engine.orchestration import ChainError, parse_chain  # noqa: E402

DEFAULT_DELAY_S = 15
DEFAULT_QUIZ_TIMEOUT_S = 90

# 备课步默认绑的完成信号：用 rag_search 强制"真的查了一次资料"（见文件头第 3 条血案）。
PLAN_TOOL_BOTH = ("read", "rag_search")
PLAN_TOOL_PROJECT = ("read", "grep")

FILL_KB = "想加才写"


class CardError(ValueError):
    """备课卡缺必填项或不合法 —— 直接报错，不猜。"""


# ---------------------------------------------------------------------------
# 一、解析备课卡
# ---------------------------------------------------------------------------

def _drop_noise(text: str) -> list[str]:
    """去掉所有"给人看的"行，只留标题行与老师真正填的内容行。

    忽略：HTML 注释（可能跨行）、`>` 引用（例子）、`*` 斜体（提示）、``` 围栏、
    `（` 开头的占位说明、空行。
    **`##` 标题必须保留**（下一步靠它切节）—— 第一版误把标题也丢了，切节直接空转。
    """
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("## "):          # 标题：保留给 _sections
            out.append(line.rstrip())
            continue
        if s.startswith((">", "*", "```", "（", "# ", "- ", "|")):
            continue
        out.append(line.rstrip())
    return out


def _sections(lines: list[str]) -> list[tuple[str, list[str]]]:
    """按 `## ` 标题切节；**同名节保留多份**（多道题会重复写「考一道选择题」）。"""
    secs: list[tuple[str, list[str]]] = []
    for line in lines:
        if line.startswith("## "):
            title = line[3:].replace("★", "").strip()
            secs.append((title, []))
        elif secs:
            secs[-1][1].append(line)
    return secs


def _first_line(body: list[str], what: str) -> str:
    for ln in body:
        if ln.strip():
            return ln.strip()
    raise CardError(f"备课卡缺「{what}」—— 这一项是必填的")


def _opt_value(text: str, label: str) -> str:
    """取「标签：值」的可选字段；值若被 `（…）` 说明包着，视为未填（用默认）。

    ⚠ 这里必须用 `[ \\t]*` 而不是 `\\s*`：`\\s` 包含换行，值留空时会把**下一行**
    吃进来（实测：`先跑一遍：`（空）被读成下一行的「讲完停几秒：20」，
    于是凭空多出一个"先跑一遍"步骤）。留空是最常见的情况，所以这个坑必踩。
    """
    m = re.search(rf"^{re.escape(label)}[ \t]*[：:][ \t]*(.*)$", text, re.M)
    if not m:
        return ""
    v = m.group(1).strip()
    if not v or v.startswith("（") or v.startswith("("):
        return ""
    v = re.sub(r"（[^）]*）\s*$", "", v).strip()
    return v


def _parse_question(i: int, body: list[str]) -> dict:
    """解析一道题：题干 / A-D / 正确答案 / 学生最可能怎么错。"""
    text = "\n".join(body)
    m = re.search(r"^题干\s*[：:]\s*(.*)$", text, re.M)
    if not m or not m.group(1).strip():
        raise CardError(f"第 {i} 题缺「题干」")
    stem = m.group(1).strip()

    opts: dict[str, str] = {}
    for letter in "ABCD":
        om = re.search(rf"^{letter}\s*[.、)]\s*(.+)$", text, re.M)
        if not om or not om.group(1).strip():
            raise CardError(f"第 {i} 题缺选项 {letter}")
        opts[letter] = om.group(1).strip()
    if len(opts) != 4:
        raise CardError(f"第 {i} 题选项不全（需要 A–D 四个）")

    am = re.search(r"^正确答案[ \t]*[：:][ \t]*([A-Da-d])[ \t]*(.*)$", text, re.M)
    if not am:
        raise CardError(f"第 {i} 题缺「正确答案」，或写的不是 A/B/C/D 单个字母")
    answer = am.group(1).upper()
    # 只认一个字母：写了「B 和 C 都对」说明这道题本身有歧义，不能替老师猜一个
    rest = am.group(2).strip()
    other = re.search(r"(?<![A-Za-z0-9])[A-D](?![A-Za-z0-9])", rest)
    if other:
        raise CardError(
            f"第 {i} 题的「正确答案」里出现了不止一个选项字母（{answer} 与 {other.group(0)}）"
            "—— 一道题只能有一个正确答案；两个都对说明这道题要重写")

    mm = re.search(r"^学生最可能怎么错\s*[：:]\s*(.+)$", text, re.M)
    mistake = mm.group(1).strip() if mm else ""

    return {"stem": stem, "options": opts, "answer": answer, "mistake": mistake}


def parse_card(text: str) -> dict:
    """备课卡文本 → 结构化内容。缺必填项就抛 CardError。"""
    lines = _drop_noise(text)
    secs = _sections(lines)
    if not secs:
        raise CardError("没找到任何 `##` 小节 —— 这看起来不是备课卡")

    def secs_named(key: str) -> list[list[str]]:
        return [b for (title, b) in secs if key in title]

    name_hits = secs_named("课名")
    if not name_hits:
        raise CardError("缺「课名」小节")
    name = _first_line(name_hits[0], "课名")

    point_hits = secs_named("必讲要点")
    if not point_hits:
        raise CardError("缺「必讲要点」小节")
    points: list[str] = []
    for ln in point_hits[0]:
        m = re.match(r"^\s*(\d)\s*[.、)]\s*(.*)$", ln)
        if not m:
            continue
        body = m.group(2).strip()
        if not body or FILL_KB in body:
            continue
        points.append(body)
    if len(points) < 3:
        raise CardError(
            f"「必讲要点」只有 {len(points)} 条，至少 3 条 —— "
            f"少于 3 条说明这还不是一节课，可以并到别的课里"
        )
    if len(points) > 5:
        raise CardError(f"「必讲要点」有 {len(points)} 条，最多 5 条（已经超了，请合并同类项）")

    closing_hits = secs_named("必须记住的一句话")
    if not closing_hits:
        raise CardError("缺「必须记住的一句话」小节")
    closing = _first_line(closing_hits[0], "必须记住的一句话")

    q_hits = secs_named("考一道选择题")
    if not q_hits:
        raise CardError("缺「考一道选择题」小节")
    questions = [_parse_question(i + 1, b) for i, b in enumerate(q_hits)]
    if len(questions) > 3:
        raise CardError(f"一道课最多 3 道题，实际 {len(questions)} 道")

    whole = "\n".join(lines)
    src = _opt_value(whole, "先查资料")
    run_flag = _opt_value(whole, "先跑一遍")
    delay_raw = _opt_value(whole, "讲完停几秒")
    material = _opt_value(whole, "学生手上的项目或教材")

    delay_s = DEFAULT_DELAY_S
    if delay_raw:
        dm = re.search(r"\d+", delay_raw)
        if not dm:
            raise CardError(f"「讲完停几秒」写的是「{delay_raw}」，没找到数字")
        delay_s = int(dm.group(0))
        if delay_s <= 0:
            raise CardError(f"「讲完停几秒」必须为正数，实际 {delay_s}")

    return {
        "name": name,
        "points": points,
        "closing": closing,
        "questions": questions,
        "source": src,
        "want_run": run_flag not in ("", "不要", "不用", "否"),
        "delay_s": delay_s,
        "material": material,
    }


# ---------------------------------------------------------------------------
# 二、生成链路表
# ---------------------------------------------------------------------------

def _plan_prompt(card: dict, tool: str) -> str:
    act = "读取" if tool == "read" else "检索"
    pts = "\n".join(f"  {i}) {p}" for i, p in enumerate(card["points"], 1))
    extra = f"\n学生手上的项目或教材：{card['material']}" if card["material"] else ""
    return (
        "当前教学环节：备课。\n"
        f"本环节的完成方式：调用 {tool} {act}本课素材（至少一次真实内容）。{extra}\n"
        f"本课主题：{card['name']}\n"
        "必讲要点（下一环节讲授时必须逐条覆盖，可补充、不可漏）：\n"
        f"{pts}\n"
        "梳理讲授提纲（先是什么、为什么、怎么用），供下一环节使用。"
    )


def _run_prompt() -> str:
    return (
        "当前教学环节：先跑一遍。\n"
        "本环节的完成方式：调用 run 工具真跑一次（复现现象或验证当前行为），拿到真实输出再往下讲。"
    )


def _explain_prompt(card: dict) -> str:
    return (
        "当前教学环节：讲授。\n"
        "按你的教学风格连续完整地展开备课提纲：直觉→结构→实例，难懂处用类比。\n"
        "必须逐条覆盖上面列出的每一条必讲要点。\n"
        f"讲完标注一句「必须记住的话」：{card['closing']}\n"
        "注意：本环节是一次性完整讲授，不要中途停下来等学生回答——学生会在讲解结束后统一作答。"
    )


def _quiz_prompt(q: dict, idx: int, total: int) -> str:
    opts = "\n".join(f"{k}. {v}" for k, v in q["options"].items())
    head = f"当前教学环节：考察理解（第 {idx} 题，共 {total} 题）。" if total > 1 else "当前教学环节：考察理解。"
    return (
        f"{head}\n"
        "本环节的完成方式：调用 ask_user 出题，题干与选项用下面这道题，正确选项填在 correct 参数。\n"
        '调用示例：ask_user(question="…", options=["A. …", "B. …", "C. …", "D. …"], correct=["…"])。\n'
        f"题目：{q['stem']}\n"
        f"{opts}\n"
        f"正确答案：{q['answer']}. {q['options'][q['answer']]}"
    )


def _fix_prompt(q: dict, idx: int, total: int) -> str:
    tag = f"（第 {idx} 题）" if total > 1 else ""
    why = q["mistake"] or "学生没抓住这道题要考的那个点"
    return (
        f"当前教学环节：答错补救{tag}。\n"
        f"先按这里给的原因讲清：{why}\n"
        "再换一个角度重讲被考的知识点，确认学生真的懂了。"
    )


def _closing_prompt(card: dict) -> str:
    return (
        "当前教学环节：收尾。\n"
        f"总结本课，必须包含这一句：{card['closing']}\n"
        "输出一次总结后立即结束本课，不要重复追问。\n"
        "收尾后如需继续其他工作，直接告诉我即可（链路结束后工具全部可用）。"
    )


def build_chain(card: dict, chain_id: str, subject: str = "通用") -> dict:
    """备课卡内容 → 链路表 dict（三条硬规则由骨架保证）。

    步序：备课 →〔可选：先跑一遍〕→ 讲授 →〔每题：考察 + 补救〕→ 收尾
    """
    steps: list[dict] = []

    use_read = bool(card["source"])
    plan_tools = list(PLAN_TOOL_PROJECT if use_read else PLAN_TOOL_BOTH)
    plan_tool = "read" if use_read else "rag_search"
    steps.append({
        "kind": "plan",
        "id": None, "step": "decompose", "tools": plan_tools,
        "prompt": _plan_prompt(card, plan_tool),
        "complete_on": f"tool:{plan_tool}",
    })

    if card["want_run"]:
        steps.append({
            "kind": "run", "id": None, "step": "run", "tools": ["run"],
            "prompt": _run_prompt(), "complete_on": "tool:run",
        })

    steps.append({
        "kind": "explain", "id": None, "step": "explain",
        "tools": list(PLAN_TOOL_PROJECT if use_read else PLAN_TOOL_BOTH),
        "prompt": _explain_prompt(card), "delay_s": card["delay_s"],
    })

    total = len(card["questions"])
    for i, q in enumerate(card["questions"], 1):
        steps.append({
            "kind": "quiz", "id": None, "step": "quiz", "tools": ["ask_user"],
            "prompt": _quiz_prompt(q, i, total), "complete_on": "tool:ask_user",
            "timeout_s": DEFAULT_QUIZ_TIMEOUT_S, "question_index": i,
        })
        steps.append({
            "kind": "fix", "id": None, "step": "review", "tools": ["read"],
            "prompt": _fix_prompt(q, i, total), "question_index": i,
        })

    steps.append({
        "kind": "closing", "id": None, "step": "review", "tools": ["read"],
        "prompt": _closing_prompt(card), "exit": True,
    })

    # ---- 编号 + 迁移（全部按索引解析，避免手写 step id 出错）----
    for i, s in enumerate(steps, 1):
        s["id"] = f"s{i}"
    by_kind: dict[str, list[int]] = {}
    for i, s in enumerate(steps):
        by_kind.setdefault(s["kind"], []).append(i)

    plan_i = by_kind["plan"][0]
    explain_i = by_kind["explain"][0]
    closing_i = by_kind["closing"][0]
    run_i = by_kind["run"][0] if "run" in by_kind else None

    def sid(i: int) -> str:
        return steps[i]["id"]

    # 备课 →（实跑 or 讲授）；失败也兜到讲授（不漏课）
    steps[plan_i]["next"] = sid(run_i) if run_i is not None else sid(explain_i)
    steps[plan_i]["on_fail"] = sid(explain_i)
    if run_i is not None:
        steps[run_i]["next"] = sid(explain_i)
        steps[run_i]["on_fail"] = sid(explain_i)

    quiz_idx = by_kind["quiz"]
    fix_idx = by_kind["fix"]
    steps[explain_i]["next"] = sid(quiz_idx[0])
    for n, qi in enumerate(quiz_idx):
        fi = fix_idx[n]
        nxt = sid(quiz_idx[n + 1]) if n + 1 < len(quiz_idx) else sid(closing_i)
        steps[qi]["on_outcome"] = {"correct": nxt, "wrong": sid(fi)}
        steps[qi]["on_fail"] = sid(fi)
        steps[qi]["on_timeout"] = sid(fi)
        steps[qi]["next"] = nxt
        steps[fi]["next"] = nxt

    order = ["id", "step", "tools", "prompt", "complete_on", "on_outcome",
             "timeout_s", "on_timeout", "delay_s", "loop", "next", "on_fail", "exit"]
    clean = []
    for s in steps:
        d = {k: s[k] for k in order if k in s and s[k] not in (None, [], {})}
        clean.append(d)

    return {
        "id": chain_id,
        "name": card["name"],
        "subject": subject,
        "entry": "s1",
        "steps": clean,
        "_card": card,
    }


# ---------------------------------------------------------------------------
# 三、自检（三条硬规则 + 结构）
# ---------------------------------------------------------------------------

def self_check(chain: dict) -> list[str]:
    """生成后自检。**三条硬规则在这里兜底** —— 骨架已保证，仍要验一遍。"""
    problems: list[str] = []
    try:
        parsed = parse_chain({k: v for k, v in chain.items() if not k.startswith("_")})
    except ChainError as e:
        return [f"parse_chain 拒绝：{e}"]
    for s in parsed.ordered_steps():
        co = s.complete_on or "text"
        if s.step == "quiz" and not co.startswith("tool"):
            problems.append(f"{s.id}: quiz 步没绑 tool 完成信号 → 会整课零提问")
        if co.startswith("tool:") and not s.on_fail:
            problems.append(f"{s.id}: tool 完成步缺 on_fail → 模型不配合会整课提前终止")
    first = parsed.ordered_steps()[0]
    if first.step == "decompose" and (first.complete_on or "text") == "text":
        problems.append(f"{first.id}: 备课步用了 text 完成信号 → 空转风险")
    return problems


def verify_yaml_text(text: str) -> list[str]:
    """把**渲染出来的文本**回读一遍。

    为什么非要验文本：`self_check` 校的是 dict，管不到引号/缩进这一层 —— 实测课名里
    一个半角冒号（`二分查找: 边界`）就让 `name:` 变成嵌套映射，文件根本解析不了，
    而 dict 是合法的，于是脚本照旧打印「已自检通过」并落盘。
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        return [f"渲染出的 YAML 解析不了：{e}"]
    try:
        parse_chain(data)
    except ChainError as e:
        return [f"渲染出的 YAML 被 parse_chain 拒绝：{e}"]
    return []


# ---------------------------------------------------------------------------
# 四、渲染 YAML（手写缩进，与仓库内置模板同风格；不用 safe_dump 以防转义/引号）
# ---------------------------------------------------------------------------

def _block(lines: list[str], indent: int) -> list[str]:
    pad = " " * indent
    return [pad + x if x else "" for x in lines]


def _q(s: str) -> str:
    """自由文本标量一律加双引号。

    课名与学科是老师填的，裸标量里一个半角冒号、`#`、或写成 `yes`，就会静默变义或
    直接解析失败 —— 这两行的可预测性比好看重要。
    """
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def render_yaml(chain: dict) -> str:
    card = chain.pop("_card", None)
    out: list[str] = []
    today = time.strftime("%Y-%m-%d")
    out.append(f"# {chain['name']} · {chain['id']}")
    out.append(f"# 由 scripts/lesson_card.py 从备课卡生成（{today}）—— 改课请改备课卡再跑一次，不要直接改这里。")
    if card is not None:
        src_note = card["source"] or "rag_search 检索资料"
        out.append(f"# 老师原始输入：{len(card['points'])} 条必讲要点 / {len(card['questions'])} 道题 / "
                   f"备课来源：{src_note} / 讲授后停顿 {card['delay_s']}s")
    out.append(f"id: {chain['id']}")
    out.append(f"name: {_q(chain['name'])}")
    out.append(f"subject: {_q(chain['subject'])}")
    out.append(f"entry: {chain['entry']}")
    out.append("steps:")
    for s in chain["steps"]:
        out.append(f"  - id: {s['id']}")
        out.append(f"    step: {s['step']}")
        out.append(f"    tools: [{', '.join(s['tools'])}]")
        if "prompt" in s:
            out.append("    prompt: |")
            out.extend(_block(s["prompt"].split("\n"), 6))
        for k in ("complete_on", "timeout_s", "delay_s", "loop"):
            if k in s:
                out.append(f"    {k}: {s[k]}")
        if "on_outcome" in s:
            out.append("    on_outcome:")
            for k, v in s["on_outcome"].items():
                out.append(f"      {k}: {v}")
        for k in ("on_timeout", "next", "on_fail"):
            if k in s:
                out.append(f"    {k}: {s[k]}")
        if s.get("exit"):
            out.append("    exit: true")
    if card is not None:
        chain["_card"] = card
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# 五、命令行
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="老师备课卡 → 教学链路 YAML（确定性转换；三条硬规则由构造保证）")
    ap.add_argument("card", help="备课卡 Markdown 文件")
    ap.add_argument("--id", required=True,
                    help="链路 id（只能字母/数字/_/-，且必须与落盘文件名一致）")
    ap.add_argument("--subject", default="通用", help="学科标签（默认 通用）")
    ap.add_argument("--out", default="data/chains", help="落盘目录（默认 data/chains）")
    ap.add_argument("--print", dest="print_only", action="store_true", help="只打印，不落盘")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的同名文件")
    args = ap.parse_args(argv)

    if not re.match(r"^[a-zA-Z0-9_-]+$", args.id):
        print(f"✗ --id「{args.id}」不合法：只能字母、数字、下划线、连字符", file=sys.stderr)
        return 1

    try:
        card_text = open(args.card, encoding="utf-8").read()
    except OSError as e:
        print(f"✗ 读不到备课卡：{e}", file=sys.stderr)
        return 1

    try:
        card = parse_card(card_text)
    except CardError as e:
        print(f"✗ 备课卡不合规：{e}", file=sys.stderr)
        return 1

    chain = build_chain(card, args.id, args.subject)
    problems = self_check(chain)
    if problems:
        print("✗ 自检不过（这是脚本的 bug，不是老师的问题）：", file=sys.stderr)
        for p in problems:
            print(f"    {p}", file=sys.stderr)
        return 1

    yaml_text = render_yaml(chain)

    # 渲染文本再验一遍：self_check 校的是 dict，看不见引号/缩进层的错。
    render_problems = verify_yaml_text(yaml_text)
    if render_problems:
        print("✗ 渲染出来的 YAML 回读不过（这是脚本的 bug，不是老师的问题）：", file=sys.stderr)
        for p in render_problems:
            print(f"    {p}", file=sys.stderr)
        return 1

    if args.print_only:
        sys.stdout.write(yaml_text)
        return 0

    os.makedirs(args.out, exist_ok=True)
    dest = os.path.join(args.out, f"{args.id}.yaml")
    if os.path.exists(dest) and not args.force:
        print(f"✗ {dest} 已存在。确认要覆盖就加 --force", file=sys.stderr)
        return 1
    with open(dest, "w", encoding="utf-8", newline="\n") as f:
        f.write(yaml_text)

    steps = chain["steps"]
    quiz_n = sum(1 for s in steps if s["step"] == "quiz")
    print(f"✓ 已生成 {dest}")
    print(f"  课名：{card['name']}")
    print(f"  共 {len(steps)} 步：备课 → "
          + ("实跑 → " if card["want_run"] else "")
          + f"讲授 → {quiz_n} 组「考察+补救」 → 收尾")
    print(f"  三条硬规则由骨架保证，已自检通过；备课步绑定 tool:{steps[0]['complete_on'].split(':')[1]}")
    print(f"  下一步：管理后台「教学链路管理」→ 校验并预览 → 确认导入，或直接 POST /api/chain {{'name': '{args.id}'}}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
