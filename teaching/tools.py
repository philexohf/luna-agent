"""教学应用层工具注册（Phase B P3，2026-08-19）。

领域专用工具：ask_user（交互提问+机械判定）/ quiz_start / quiz_answer / quiz_review /
learning_path / 学科桥（math/chinese/english/code/render）/ 附件读取。
通用工具（read/grep/run 等）在 engine/tools.py，由本模块 make_tools 组合两者。
"""

import json
import os
import re
import time
from typing import Any, Callable

# 学科专用实现在本包（teaching/）——引擎不携带学科知识。
# 统一用包前缀导入（与 cli/server/测试一致），不依赖项目根在 sys.path 的隐式前提
# 注（v2.27 接缝契约）：引擎私有符号（_approval_family/_resolve_path 等）不再 re-export
# 中转——消费方（测试/工具）直连 engine.tools，教学层不做引擎的"事实入口"
from luna_agent.engine.tools import (  # noqa: F401 —— 常量与框架类 re-export（组合工厂的公开面）
    MAX_GREP_FILES,
    MAX_GREP_MATCHES,
    MAX_READ_LINES,
    TodoList,
    Tool,
    make_engine_tools,
    set_tool_cancel,
    tool_cancelled,
)
from luna_agent.engine.safety import SafetyPolicy  # noqa: F401
from luna_agent.engine.uploads import read_upload_handler
from luna_agent.teaching.chinese import chinese_quiz, chinese_verify
from luna_agent.teaching.code import code_quiz_handler, code_run_handler
from luna_agent.teaching.english import english_quiz_handler, english_verify as english_verify_handler
from luna_agent.teaching.math import kinds_catalog, math_calc, math_problem, math_verify
from luna_agent.teaching.render import MAX_CODE_CHARS, render_handler


def teaching_skill_save_handler(skill_store):
    """教法技能卡沉淀 handler（skill_store 由装配层注入；None 时提示未启用）。"""

    def _save(args: dict[str, Any]) -> str:
        if skill_store is None:
            return "技能卡存储未启用"
        topic = str(args.get("topic", "")).strip()
        approach = str(args.get("approach", "")).strip()
        if not topic or not approach:
            return "参数错误: topic 与 approach 必填"
        card = skill_store.record_skill(
            topic, approach, evidence=str(args.get("evidence", "")).strip()
        )
        return f"已沉淀技能卡: {topic}（当前命中 {card['hit_count']} 次）"

    return _save


def make_teaching_tools(
    project_root: str,
    rag_kb=None,
    learner_store=None,
    ask_callback: Callable[[str, list[str], bool, bool], dict] | None = None,
    english_grades: dict | None = None,
    uploads_dir: str | None = None,
    generated_dir: str | None = None,
    skill_store=None,
    render_max_code_chars: int | None = None,
) -> list[Tool]:
    """装配教学专用工具（ask_user/quiz_*/learning_path/学科桥/附件/绘图）。"""
    root = os.path.abspath(project_root)
    _render_limit = render_max_code_chars or MAX_CODE_CHARS

    def quiz_start(args: dict[str, Any]) -> str:
        """从 RAG 知识库或项目源码生成结构化测验，并持久化会话状态。"""
        import json as _json
        import time as _time

        topic = args["topic"]
        count = int(args.get("count", 5))
        source = args.get("source", "rag")
        if source == "rag" and rag_kb:
            hits = rag_kb.search(topic, top_k=max(count * 2, 8))
            if not hits:
                return f"RAG 知识库中未找到与「{topic}」相关的内容。"
            context = "\n\n".join(
                f"【{h.section}】\n{h.text[:800]}" for h in hits
            )
            source_label = f"RAG 知识库（{', '.join(h.section for h in hits[:5])}）"
        elif source == "code":
            return "代码出题暂未实现，请先用 source=rag。"
        else:
            return "缺少出题素材。"
        # 持久化测验会话：防止对话裁剪后状态丢失
        session = {
            "topic": topic,
            "source": source_label,
            "count": count,
            "context": context[:3000],
            "questions": [],
            "answers": [],
            "current": 0,
            "status": "active",
            "started_at": _time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        if learner_store:
            session_path = learner_store.quiz_session_path
            # 覆盖前检查进行中的测验（审核 P2）：旧进度不静默丢弃
            try:
                with open(session_path, encoding="utf-8") as f:
                    prev = _json.load(f)
                if (prev.get("status") == "active"
                        and prev.get("current", 0) < len(prev.get("questions") or [])):
                    remaining = len(prev["questions"]) - prev["current"]
                    return (
                        f"⚠️ 检测到进行中的测验（主题: {prev.get('topic', '未知')}，还剩 {remaining} 题）。"
                        "请先用 quiz_answer 继续该测验；若确定放弃并重新开始，再次调用本工具将覆盖旧进度。"
                    )
            except (OSError, ValueError, TypeError):
                pass
            try:
                with open(session_path, "w", encoding="utf-8") as f:
                    _json.dump(session, f, ensure_ascii=False, indent=2)
            except OSError:
                pass
        return (
            f"[quiz-context]\n"
            f"主题: {topic} | 来源: {source_label} | 题目数: {count}\n\n"
            f"{context}\n\n"
            f"[quiz-instruction]\n"
            f"请基于以上素材生成 {count} 道结构化题目，覆盖「基础→进阶→挑战」三梯度。\n"
            f"题型按难度分配：基础=选择题、进阶=填空题、挑战=简答题。\n"
            f"每道题用 JSON 格式输出：\n"
            f'{{"qid":"q-1","qtype":"choice|fill|short","topic":"主题","difficulty":1-5,'
            f'"question":"题目","options":["A","B","C","D"],"answer":"正确答案","explanation":"解析"}}\n'
            f"每出一题后等待学生作答（学生用 quiz_answer 提交答案），不要一次出完。"
            f"出题结束请明确说「开始答题」。"
        )

    def quiz_answer(args: dict[str, Any]) -> str:
        """提交当前测验题的答案，持久化答题记录。"""
        import json as _json
        import time as _time

        answer = args["answer"]
        session_info = ""
        if learner_store:
            session_path = learner_store.quiz_session_path
            if os.path.isfile(session_path):
                try:
                    with open(session_path, encoding="utf-8") as f:
                        session = _json.load(f)
                    session["answers"].append({
                        "answer": answer[:500],
                        "ts": _time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "question_index": session["current"],
                    })
                    session["current"] += 1
                    total = session["count"]
                    current = session["current"]
                    with open(session_path, "w", encoding="utf-8") as f:
                        _json.dump(session, f, ensure_ascii=False, indent=2)
                    session_info = f"（答题进度: {current}/{total}）"
                except (OSError, json.JSONDecodeError):
                    pass
        return (
            f"[quiz-answer] 学生答案已提交 {session_info}\n"
            f"学生回答: {answer[:500]}\n"
            "1. 对照上一题的正确答案判定对错\n"
            "2. 给出详细解析（对在哪 / 错在哪）\n"
            "3. 如果答错，把这道题 + 正确答案 + 错误分析用 memory_save 沉淀到「quiz-wrong-<话题>」\n"
            "4. 推进到下一题，或全部答完后给出总结报告（正确率 / 薄弱环节 / 建议）\n"
            "5. 如果全部答完，用 learning_path(action='update') 更新当前学习路径节点状态"
        )

    def quiz_review(args: dict[str, Any]) -> str:
        """艾宾浩斯间隔重复：从用户层错题本找出到期的错题，推送给学生复测（ADR #19 跨导师共享）。"""
        import json as _json
        import os as _os
        import time as _time
        import re as _re

        if learner_store is None:
            return "学员档案未启用，无法进行错题复习。"

        state: dict[str, dict] = learner_store.load_json("quiz-review-state.json") or {}

        now = _time.time()
        action = args.get("action", "check")

        # ── complete: 标记复习完成 ──
        if action == "complete":
            topic = args.get("topic", "").strip()
            if topic:
                # 状态键归一化：check 分支按裸主题名读写，前缀会造成两套键、复习间隔永不推进
                topic = topic[len("quiz-wrong-"):] if topic.startswith("quiz-wrong-") else topic
                info = state.get(topic, {})
                info["review_count"] = int(info.get("review_count", 0)) + 1
                info["last_review"] = _time.strftime("%Y-%m-%dT%H:%M:%S")
                state[topic] = info
                reviewed_count = info["review_count"]
            else:
                # 批量完成所有到期专题
                reviewed_count = 0
                wrong_topics = learner_store.wrong_topics()
                for t in wrong_topics:
                    content = learner_store.read_wrong(t)
                    if not content.strip():
                        continue
                    info = state.get(t, {"review_count": 0, "last_review": ""})
                    review_count = int(info.get("review_count", 0))
                    last_review = info.get("last_review", "")
                    if not last_review:
                        # 首次基准：文件 mtime（错题最近沉淀时间）；与 check 分支同语义，
                        # 避免批量/单题两条路径基准不一致（审核 P2：间隔虚增）
                        last_ts = learner_store.wrong_mtime(t)
                        last_review = (_time.strftime("%Y-%m-%dT%H:%M:%S", _time.localtime(last_ts))
                                       if last_ts else "")
                        info["last_review"] = last_review
                    try:
                        last_ts = _time.mktime(_time.strptime(last_review[:19], "%Y-%m-%dT%H:%M:%S"))
                    except ValueError:
                        last_ts = 0
                    INTERVALS = [86400, 259200, 604800, 2592000]
                    interval = INTERVALS[min(review_count, len(INTERVALS) - 1)]
                    if now - last_ts >= interval:
                        info["review_count"] = review_count + 1
                        info["last_review"] = _time.strftime("%Y-%m-%dT%H:%M:%S")
                        state[t] = info
                        reviewed_count += 1
            learner_store.save_json("quiz-review-state.json", state)
            return (
                f"✅ 错题复习状态已更新（{reviewed_count} 个专题）。"
                f"下次复习间隔: 第{info.get('review_count',1)}轮"
                if topic else f"✅ 批量更新完成（{reviewed_count} 个专题）。"
            )

        # ── check: 查找到期错题 ──
        INTERVALS = [86400, 259200, 604800, 2592000]
        wrong_topics = learner_store.wrong_topics()
        if not wrong_topics:
            return "📭 暂无已沉淀的错题。先做几次测验，答错的题目会自动沉淀到错题本。"

        due: list[dict] = []
        all_count = 0
        for topic_name in wrong_topics:
            content = learner_store.read_wrong(topic_name)
            if not content.strip():
                continue
            blocks = _re.split(r"\n## \d{4}-\d{2}-\d{2} \d{2}:\d{2}\n", content)
            actual_blocks = [b.strip() for b in blocks if b.strip() and not b.strip().startswith("# ")]
            block_count = len(actual_blocks) if actual_blocks else 1

            info = state.get(topic_name, {})
            review_count = int(info.get("review_count", 0))
            last_review = info.get("last_review", "")
            if not last_review:
                last_ts = learner_store.wrong_mtime(topic_name)
                last_review = _time.strftime("%Y-%m-%dT%H:%M:%S", _time.localtime(last_ts)) if last_ts else _time.strftime("%Y-%m-%dT%H:%M:%S")
                info["last_review"] = last_review
                state.setdefault(topic_name, info)

            if review_count >= len(INTERVALS):
                interval = INTERVALS[-1]
            else:
                interval = INTERVALS[review_count]

            try:
                last_ts = _time.mktime(_time.strptime(last_review[:19], "%Y-%m-%dT%H:%M:%S"))
            except ValueError:
                last_ts = 0

            due_seconds = now - last_ts
            if due_seconds >= interval:
                due.append({
                    "topic": topic_name,
                    "count": block_count,
                    "review_count": review_count,
                    "next_level": review_count + 1,
                    "hours_ago": round(due_seconds / 3600, 1),
                })
            all_count += block_count
        learner_store.save_json("quiz-review-state.json", state)

        if not due:
            return (
                f"📚 共有 {len(wrong_topics)} 个错题专题（{all_count} 道错题），"
                f"当前没有到期的复习任务。最近沉淀的题目还需要更多时间消化。\n"
                "可以主动用 quiz_start 开启新测验，或继续学习新内容。"
            )

        due.sort(key=lambda x: -x["hours_ago"])

        lines = [f"📋 **到期错题复习** — 共 {len(due)} 个专题需要复测\n"]
        lines.append("| 专题 | 错题数 | 已复习 | 距上次 |")
        lines.append("|------|--------|--------|--------|")
        for d in due:
            topic_label = d["topic"].replace("quiz-wrong-", "")
            lines.append(f"| {topic_label} | {d['count']} | {d['review_count']} 次 | {d['hours_ago']:.0f}h 前 |")
        lines.append("")

        lines.append("**指令**:")
        lines.append("1. 按上表顺序逐专题复测，每个专题从记忆库随机抽 1-2 道原错题重新提问")
        lines.append("2. 学生答对 → 出下一题；学生答错 → 再解析一遍")
        lines.append("3. 全部复测完成后调用 quiz_review(action='complete', topic='<专题>') 更新间隔")
        lines.append("")

        return "\n".join(lines)

    def learning_path(args: dict[str, Any]) -> str:
        """生成或查看知识驱动的学习路径，状态持久化到 learning-path.json。"""
        import json as _json
        import time as _time

        action = args.get("action", "view")
        topic = args.get("topic", "")
        if not rag_kb:
            return "RAG 知识库未启用，无法构建学习路径。"
        tree: dict[str, list[str]] = {}
        seen: set[str] = set()
        for c in rag_kb.chunks:
            parts = c.section.split("#")
            if len(parts) < 2:
                continue
            chapter = parts[0].replace(".md", "")
            section = parts[1].strip()
            key = f"{chapter}#{section}"
            if key not in seen:
                seen.add(key)
                tree.setdefault(chapter, []).append(section)
        if not tree:
            return "无法从知识库提取章节结构。请先在 RAG/ 目录放入教学文档。"
        # 读取持久化状态（用户层学情，ADR #19：跨导师共享学习进度）
        statuses: dict[str, str] = {}
        if learner_store:
            data = learner_store.load_json("learning-path.json")
            if data:
                statuses = data.get("nodes", {})
        if action == "update":
            if not topic:
                return "update 操作需要 topic 参数指定知识点名称。"
            statuses[topic] = args.get("status", "mastered")
            if learner_store:
                learner_store.save_json(
                    "learning-path.json",
                    {"nodes": statuses, "updated_at": _time.strftime("%Y-%m-%dT%H:%M:%S")},
                )
            return f"✅ 已更新学习路径: {topic} → {statuses[topic]}"
        if action == "view" or action == "plan":
            icon_map = {"mastered": "✅", "learning": "🟡", "not_started": "⏳"}
            lines: list[str] = []
            for ch, sections in tree.items():
                lines.append(f"\n## {ch}")
                for s in sections:
                    node_id = f"{ch}#{s}"
                    st = statuses.get(s, statuses.get(node_id, "not_started"))
                    icon = icon_map.get(st, "⬜")
                    lines.append(f"  {icon} {s}")
            header = "📚 学习路径:\n" if action == "view" else f"📖 到达「{topic}」的学习路径:\n"
            return header + "\n".join(lines)
        return "action 仅支持 view / plan / update"

    def ask_user(args: dict[str, Any]) -> str:
        """向学生提问（带可选答案），等待交互式作答。

        question: 问题文本 | options: 选项列表 | multi: 是否多选（默认 false）
        correct: 正确选项列表（须与 options 中对应选项的完整文本一致）——提供后机械判定
        对错并输出 outcome 信号（教学链路据此分流）；不提供则不判定（信号缺失不撒谎）。
        allow_skip: 是否允许跳过（默认 true）。
        """
        question = args.get("question", "")
        options = args.get("options", [])
        correct = args.get("correct")
        multi = bool(args.get("multi", False))
        allow_skip = bool(args.get("allow_skip", True))
        if not question:
            return "参数错误: question 不能为空"
        if not isinstance(options, list) or len(options) == 0:
            return "参数错误: options 不能为空且必须是数组"
        if correct is not None and (
            not isinstance(correct, list) or not all(isinstance(c, str) for c in correct)
        ):
            return "参数错误: correct 应为字符串数组（与 options 中的选项文本一致）"
        if ask_callback is None:
            lines = [f"问题: {question}", ""]
            for opt in options:
                lines.append(f"  {opt}")
            if allow_skip:
                lines.append("  (输入 'skip' 跳过)")
            lines.append("\n请在聊天中直接回复选项（如 A、B）或输入 'skip' 跳过:")
            return "\n".join(lines)
        result = ask_callback(question, options, multi, allow_skip)
        if result.get("skipped"):
            return (
                "[ask-result]\n"
                "学生选择跳过。请尊重选择，给一个简短提示后继续下一个知识点。\n"
                "[outcome:skip]"
            )
        answer = result.get("answer", "")
        if not correct:
            # 未声明正确选项：不判定对错，不输出 outcome（链路不据此分流——信号缺失不撒谎）
            return (
                f"[ask-result]\n"
                f"学生选择: {answer}\n"
                f"原题: {question}\n"
                f"（本题未声明正确选项，未判定对错）请结合学生作答给出解析并推进教学。"
            )
        # 机械判定（v2.16 教学链路 outcome 信号）：判定规则=数据（correct 参数），
        # 判定机制=整串匹配——选项文本含中文逗号不再被切碎（2026-08-18 修复：
        # 旧实现把整个 options 当正确集 + re.split 切碎答案 → outcome 与真实对错无关）。
        # 单选=答案整串命中正确项；多选=前端按换行拼接所选选项（选项为单行文本，\n 无歧义），
        # 逐行整串匹配且要求正确项全覆盖（部分作答判 wrong——判定必须确定，不做部分得分）。
        correct_set = {str(c).strip().lower() for c in correct if str(c).strip()}
        ans = str(answer).strip().lower()
        if multi:
            lines = [l.strip() for l in re.split(r"[\r\n]+", ans) if l.strip()]
            outcome = "correct" if (
                lines
                and all(l in correct_set for l in lines)
                and all(c in lines for c in correct_set)
            ) else "wrong"
        else:
            outcome = "correct" if ans in correct_set else "wrong"
        return (
            f"[ask-result]\n"
            f"学生选择: {answer}\n"
            f"原题: {question}\n"
            f"正确选项: {json.dumps(correct, ensure_ascii=False)}\n"
            f"机械判定: 学生答案{'匹配' if outcome == 'correct' else '不匹配'}正确选项。"
            f"请给解析并推进教学。多选需逐个选项核查。\n"
            f"[outcome:{outcome}]"
        )

    def english_quiz(args: dict[str, Any]) -> str:
        """英语课标出题入口：程序化校验参数（年级/知识点超纲），返回出题基准块。

        实现与基准在 teaching/english.py（引擎不携带学科知识）；
        本工具只负责把配置注入的 english_grades 交给领域模块。
        """
        return english_quiz_handler(english_grades, args)

    def english_verify(args: dict[str, Any]) -> str:
        """英语程序化判题：由题目 id 重放生成器取回标准答案再比对（模型只负责讲解）。

        实现与规则表在 teaching/english.py；本工具只做转发（与 chinese_verify 同构）。
        """
        return english_verify_handler(args)

    return [
        Tool(
            name="ask_user",
            description="【必用】向学生出选择题/判断题时调用此工具，呈现可点击的选项卡片。"
            "严禁以纯文本形式输出 A/B/C/D 选项让学生手动输入——必须用本工具。"
            "学生点击选项后结果回传给 agent，据此判定对错、给解析。"
            "若题目有明确正确答案，必须在 correct 参数给出正确选项的完整文本（与 options 一致）"
            "——系统据此机械判定对错并输出 outcome 信号（教学链路靠它分流：答对/答错走不同环节）。",
            parameters={
                "question": {"type": "string", "description": "问题文本，如「Transformer 的 Q、K、V 代表什么？」。"
                            "题库题目（chinese_quiz 等）必须原样呈现——不得补全/还原/改写题面（挖空题的空位是设计）"},
                "options": {
                    "type": "array",
                    "description": "选项列表，如 ['A. Query, Key, Value', 'B. Queue, Kernel, Vector']",
                    "items": {"type": "string"},
                },
                "correct": {
                    "type": "array",
                    "description": "正确选项列表：必须与 options 中对应选项的完整文本逐字一致。"
                    "提供后系统机械判定学生答案对错并输出 outcome 信号；不提供则不判定（仅回传答案）。",
                    "items": {"type": "string"},
                    "optional": True,
                },
                "multi": {"type": "boolean", "description": "是否多选（默认 false）", "optional": True},
                "allow_skip": {"type": "boolean", "description": "是否允许跳过（默认 true）", "optional": True},
            },
            handler=ask_user,
            readonly=True,
        ),
        Tool(
            name="quiz_start",
            description="基于 RAG 知识库或项目源码生成结构化测验。"
            "参数 topic 为主题关键词（如 'Transformer'），count 为题目数（默认 5），source 为 rag 或 code。"
            "生成后系统自动推进答题流程，学生逐题作答。",
            parameters={
                "topic": {"type": "string", "description": "测验主题关键词"},
                "count": {"type": "integer", "description": "题目数量（默认 5）", "optional": True},
                "source": {"type": "string", "description": "出题素材来源: rag（知识库）或 code（源码）", "optional": True},
            },
            handler=quiz_start,
        ),
        Tool(
            name="quiz_answer",
            description="提交当前测验题的答案。系统自动判定对错、给出解析，错题自动沉淀到记忆库。"
            "全部答完后输出总结报告（正确率 / 薄弱环节）。",
            parameters={
                "answer": {"type": "string", "description": "学生的答案"},
            },
            handler=quiz_answer,
        ),
        Tool(
            name="quiz_review",
            description="艾宾浩斯间隔重复复习：从记忆库读取已沉淀错题，检查哪些需要复测，"
            "返回到期列表。action='check'（默认）查看到期列表；action='complete' 标记复习完成并更新间隔。",
            parameters={
                "action": {"type": "string", "description": "check（查看到期列表）或 complete（标记完成）", "optional": True},
                "topic": {"type": "string", "description": "完成复习的专题名（action=complete 时可指定，不指定则批量更新全部到期专题）", "optional": True},
            },
            handler=quiz_review,
            readonly=True,
        ),
        Tool(
            name="learning_path",
            description="从 RAG 知识库章节结构生成学习路径。action='view' 查看章节索引，"
            "'plan' 规划到达某话题的路径，'update' 更新知识点掌握状态。",
            parameters={
                "action": {"type": "string", "description": "view / plan / update"},
                "topic": {"type": "string", "description": "目标话题（plan/update 时必填）", "optional": True},
            },
            handler=learning_path,
            readonly=True,
        ),
        Tool(
            name="math_calc",
            description="数学精确计算（sympy）：expression 为表达式/方程，operation 可选 "
            "simplify（默认）/ solve / evalf / integrate / diff / factor / expand / limit。"
            "方程如 'x**2 = 4'，表达式如 'sqrt(8)'。教学每一行计算都必须调用本工具，严禁心算。",
            parameters={
                "expression": {"type": "string", "description": "表达式或方程，如 '2*x + 3 = 11' 或 'sqrt(8)'"},
                "operation": {"type": "string", "description": "simplify/solve/evalf/integrate/diff/factor/expand/limit（可选）", "optional": True},
                "at": {"type": "string", "description": "limit 的趋近点（可选，默认 0）", "optional": True},
            },
            handler=math_calc,
            readonly=True,
        ),
        Tool(
            name="math_verify",
            description="验证数学答案：给 expected（期望值）直接比较；或给 problem（原方程）"
            "回代判定。学生答案经此工具确认无误后再判定对错，避免模型主观判断出错。",
            parameters={
                "problem": {"type": "string", "description": "原题目/方程，如 'x**2 = 4'（可选）", "optional": True},
                "expected": {"type": "string", "description": "期望答案（可选，与 problem 二选一）", "optional": True},
                "answer": {"type": "string", "description": "学生的答案"},
            },
            handler=math_verify,
            readonly=True,
        ),
        Tool(
            name="math_problem",
            description="按模板生成数学题（人教版六上+六下全册 25 个题型）并预生成标准答案与解析。"
            "kind 按册/单元分组：" + kinds_catalog()
            + "。答案由程序算出，保证正确；圆类题一律按 π=3.14 计算、分数答案保留分数形式、"
            "比写成 a:b（与教材口径一致）。count 可一次出多题（最多 10）。"
            "出数学题必须用它，严禁自己编题。",
            parameters={
                "kind": {"type": "string", "description": kinds_catalog()},
                "level": {"type": "string", "description": "junior（简单）/senior（复杂），可选", "optional": True},
                "count": {"type": "integer", "description": "一次出题数（默认 1，最多 10）", "optional": True},
            },
            handler=math_problem,
            readonly=True,
        ),
        Tool(
            name="chinese_quiz",
            description="语文字词程序化出题（五年级多音字/形近字/易错成语）。从受控题库抽题，"
            "返回题干与选项（不含标准答案）。出语文题必须用它，严禁自己编题——"
            "你自己编的字词题曾连续出错（选项全对、答案自相矛盾）。",
            parameters={
                "kind": {"type": "string", "description": "题型: polyphone（多音字）/ lookalike（形近字）/ idiom（易错成语）/ all（混合，可选，默认 all）", "optional": True},
                "count": {"type": "integer", "description": "一次抽题数（默认 1，最多 5）", "optional": True},
            },
            handler=chinese_quiz,
            readonly=True,
        ),
        Tool(
            name="chinese_verify",
            description="语文字词程序化判题：按题目 id 从题库取标准答案比对学生的选择，"
            "返回判定、标准答案与解析。判题必须用它，严禁自己判定对错——你的判定历史上错过。",
            parameters={
                "id": {"type": "string", "description": "题目 id（chinese_quiz 返回的编号，如 poly-001）"},
                "answer": {"type": "string", "description": "学生的选择（选项原文或字母 A/B/C/D）"},
            },
            handler=chinese_verify,
            readonly=True,
        ),
        Tool(
            name="english_quiz",
            description="英语课标出题（小学 3-6 年级）：先用年级/知识点做超纲校验，再**程序化生成题目与标准答案**"
            "（规则变换 + 有限例外表，如三单 goes、过去式 went、现在进行时 is running），"
            "返回题干、选项与判题指令。干扰项是程序生成的常见错误形式。"
            "题型为 reading_comprehension 或知识点不在规则表内时，回落为「基准块 + 模型生成」，"
            "此时题目**没有程序真值**，须向学生标注为 AI 生成。出英语题必须先调用本工具。",
            parameters={
                "grade": {"type": "integer", "description": "年级（3-6）"},
                "knowledge_points": {
                    "type": "array",
                    "description": "知识点列表，如 ['一般过去时','动词过去式']。"
                    "程序化出题支持：名词单复数基础 / be动词am/is/are / 一般现在时 / can情态动词 / "
                    "一般过去时 / 一般将来时will / 现在进行时 / 比较级最高级",
                    "items": {"type": "string"},
                },
                "textbook_version": {"type": "string", "description": "教材版本：人教版/外研版（可选，默认人教版）", "optional": True},
                "question_type": {"type": "string", "description": "题型：single_choice/fill_blank/reading_comprehension（可选，默认 single_choice）", "optional": True},
                "count": {"type": "integer", "description": "题量（可选，默认 5，1-10）", "optional": True},
            },
            handler=english_quiz,
            readonly=True,
        ),
        Tool(
            name="english_verify",
            description="英语程序化判题：按题目 id 重放生成器取回标准答案，比对学生的选择，"
            "返回判定、标准答案与解析。判题必须用它，严禁自己判定对错——"
            "标准答案只存在于程序里，你凭记忆复述会出错（与 chinese_verify 同构）。",
            parameters={
                "id": {"type": "string", "description": "题目 id（english_quiz 返回的编号，如 eng-past_tense-123456）"},
                "answer": {"type": "string", "description": "学生的选择（选项原文或字母 A/B/C/D）"},
            },
            handler=english_verify,
            readonly=True,
        ),
        Tool(
            name="read_upload",
            description="读取用户上传的附件全文（PDF/MD/PY/TXT 等已提取为文本，v2.13）。"
            "参数 file_id 来自对话中的 [附件 xxx] 标记。附件与项目根无关，可随时读取；"
            "对话里只注入截断预览，需要全文/后文时必须调用本工具。",
            parameters={
                "file_id": {"type": "string", "description": "附件 id（对话中 [附件 xxx] 标记里的 xxx）"},
            },
            handler=lambda args: read_upload_handler(uploads_dir, args),
            readonly=True,
        ),
        Tool(
            name="code_run",
            description="程序化执行学生 Python 代码并返回真实输出/错误行号（编程教学的判题基准）。"
            "讲解任何代码片段前必须先用本工具跑一遍拿真实结果——严禁读代码猜输出"
            "（LLM 读代码讲错是高频事故）。expected 提供时自动对照判定。",
            parameters={
                "code": {"type": "string", "description": "学生代码（Python）"},
                "language": {"type": "string", "description": "语言（仅 python，可选）", "optional": True},
                "input": {"type": "string", "description": "stdin 输入（可选）", "optional": True},
                "expected": {"type": "string", "description": "期望输出（可选，提供则程序化判定）", "optional": True},
                "timeout": {"type": "integer", "description": "超时秒数（可选，默认 5，1-15）", "optional": True},
            },
            handler=code_run_handler,
            readonly=True,
        ),
        Tool(
            name="code_quiz",
            description="编程程序化出题（Python 输出题）：模板随机参数生成代码题目，"
            "标准答案由真实执行生成（零错误，不靠 LLM 心算）。出编程输出题必须用它，严禁自编。"
            "kind: loop/conditional/list/slice/all。",
            parameters={
                "kind": {"type": "string", "description": "题型: loop/conditional/list/slice/all（可选，默认 all）", "optional": True},
                "count": {"type": "integer", "description": "题目数（可选，默认 1，1-5）", "optional": True},
            },
            handler=code_quiz_handler,
            readonly=True,
        ),
        Tool(
            name="render",
            description="赫尔墨斯速写：执行 matplotlib/cv2 绘图代码并把生成的图像展示给学生（v2.15）。"
            "数学函数图像、物理曲线、科学可视化、编程数据图、OpenCV 图像处理演示都用它——"
            "讲解图像类内容必须实际画出来，严禁凭空描述图形。"
            "image_path 提供教学项目内图片（服务端校验），以变量 img（cv2 BGR 数组）注入代码；"
            "code 留空 + image_path = 直接展示图片。图像生成后自动显示在聊天里，"
            "你的回复直接对着图讲解即可，无需在正文重复粘贴图片链接。"
            "仅接受纯绘图/图像处理代码（matplotlib/numpy/pandas/scipy/cv2 计算 API），"
            "不允许文件读写、网络、子进程、GUI 窗口、摄像头与系统调用（含 cv2.imread/imwrite/imshow）。"
            "循环/回环通路推荐用内置 loop_back() 辅助函数（自动沿图外缘连续绕行：出口→通道→入口一条线，"
            "不压框、不断线）；自行手绘时同样必须连续相接且不得穿过框体。"
            # v2.28 绘图指引：这四条都是真实事故的沉降（详见 docs/render绘图指引.md）
            "绘图四条硬规矩：①箭头用 matplotlib.patches.FancyArrowPatch 或 "
            "ax.annotate(arrowprops=dict(arrowstyle='->'))——plt.Line2D 不吃 arrowstyle 参数；"
            "②画布是白底，不要用白色/极浅色画线或写文字（会看不见），对比色一律用深色；"
            "③不要写 class 定义或子类（安全白名单会拒 dunder 调用），直接用现成图元类传参；"
            "④分层/架构图一律用内置 layer_stack() 原语：框高由「标题带 + 行数」算出，"
            "标题与正文按构造不重叠（手算坐标必然压字——实测 5 层全撞）；它返回各层 bbox，"
            "连线也用返回值锚定。"
            f"代码上限 {_render_limit} 字符，超限会被拒绝。",
            parameters={
                "code": {"type": "string", "description": "matplotlib/cv2 绘图代码（Python，无需 plt.savefig，自动保存；image_path 提供时可省略）", "optional": True},
                "image_path": {"type": "string", "description": "教学项目内的图片路径（如 image/tamamonomae1.png，可选；提供则以 img 变量注入）", "optional": True},
                "timeout": {"type": "integer", "description": "超时秒数（可选，默认 15，1-20）", "optional": True},
            },
            handler=lambda args: render_handler(
                args, generated_dir=generated_dir, project_root=root,
                max_code_chars=render_max_code_chars,
            ),
            readonly=True,
        ),
        Tool(
            name="teaching_skill_save",
            description="沉淀「对当前学生/知识点有效的教法」为技能卡（v2.26 对1 L4）："
            "当某种讲法被学生接受（听懂/做对题/反馈积极）时调用，下次同类知识点自动注入复用。"
            "topic 为知识点，approach 为有效教法描述，evidence 为效果证据。"
            "只沉淀验证有效的教法——效果未知或失败的不沉淀。",
            parameters={
                "topic": {"type": "string", "description": "知识点"},
                "approach": {"type": "string", "description": "有效教法描述"},
                "evidence": {"type": "string", "description": "效果证据（学生反应/正确率变化，可选）", "optional": True},
            },
            handler=teaching_skill_save_handler(skill_store),
            # L4 门控（v2.27）：技能卡存储未装配时从 schema 隐藏
            check_fn=lambda: skill_store is not None,
        ),
    ]


# 原 make_tools 的工具顺序（tests/UI 依赖此顺序；保持与拆分前逐项一致）
# 工具顺序即注入 prompt 的顺序。注意：**不在此表内的工具会被静默丢弃**
# （make_tools 末尾按本表过滤）——新增工具务必同步登记，否则「注册了却调不到」。
_TOOL_ORDER = [
    "read", "grep", "list", "run", "edit", "write",
    "memory_search", "memory_save", "ask_user", "todo_write",
    "quiz_start", "quiz_answer", "quiz_review", "learning_path",
    "math_calc", "math_verify", "math_problem",
    "chinese_quiz", "chinese_verify", "english_quiz", "english_verify",
    "read_upload", "code_run", "code_quiz", "render",
    "rag_search", "teaching_skill_save",
]


def make_tools(
    project_root: str,
    interactive_confirm: bool = False,
    confirm: Callable[[str, dict[str, Any]], bool] | None = None,
    snapshot_manager=None,
    memory_store=None,
    editable_exts: tuple[str, ...] = (".py", ".yaml", ".yml", ".md", ".txt", ".json"),
    protected_substrings: tuple[str, ...] = ("checkpoints", ".git", "__pycache__", "data", "node_modules"),
    policy: SafetyPolicy | None = None,
    rag_kb=None,
    protected_root: str | None = None,
    approve_commands: bool = False,
    todo_list: TodoList | None = None,
    ask_callback: Callable[[str, list[str], bool, bool], dict] | None = None,
    approve_token_ttl: float = 0,
    english_grades: dict | None = None,
    uploads_dir: str | None = None,
    generated_dir: str | None = None,
    learner_store=None,
    clarify: Callable[[str, list[str] | None], str] | None = None,
    skill_store=None,
    approve_whitelist_path: str | None = None,
    render_max_code_chars: int | None = None,
    run_memory_mb: int = 0,
) -> list[Tool]:
    """组合完整工具集（Phase B P7 后正典位置：教学装配层）。

    引擎通用工具（engine/tools.py）+ 教学专用工具（本模块）按原顺序合并；
    quiz-wrong-* 错题回池在应用层包装（引擎 memory_save 保持通用）。行为与拆分前一致。
    """
    root = os.path.abspath(project_root)
    policy = policy or SafetyPolicy()
    # 英语课标基准：优先调用方传入（agent 从配置注入），缺省回退 DEFAULT_CONFIG（三处同步）
    if english_grades is None:
        from luna_agent.teaching.config import DEFAULT_CONFIG

        english_grades = DEFAULT_CONFIG.get("english", {}).get("grades", {})
    # 附件目录：优先调用方传入；缺省回退智能体包根 data/uploads
    if uploads_dir is None:
        uploads_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "uploads")
    # 绘图产物目录（render 工具）：缺省回退智能体包根 data/generated
    if generated_dir is None:
        generated_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "generated")

    base = make_engine_tools(
        project_root,
        interactive_confirm=interactive_confirm,
        confirm=confirm,
        snapshot_manager=snapshot_manager,
        memory_store=memory_store,
        editable_exts=editable_exts,
        protected_substrings=protected_substrings,
        policy=policy,
        protected_root=protected_root,
        approve_commands=approve_commands,
        todo_list=todo_list,
        approve_token_ttl=approve_token_ttl,
        rag_kb=rag_kb,
        clarify=clarify,
        approve_whitelist_path=approve_whitelist_path,
        run_memory_mb=run_memory_mb,
    )
    teaching = make_teaching_tools(
        project_root,
        rag_kb=rag_kb,
        learner_store=learner_store,
        ask_callback=ask_callback,
        english_grades=english_grades,
        uploads_dir=uploads_dir,
        generated_dir=generated_dir,
        skill_store=skill_store,
        render_max_code_chars=render_max_code_chars,
    )

    by_name = {t.name: t for t in base + teaching}

    # quiz-wrong-* 话题的错题回池是教学逻辑：引擎 memory_save 保持通用，
    # 此处在应用层包一层（行为与拆分前一致）
    ms = by_name.get("memory_save")
    if ms is not None and learner_store is not None:
        _engine_save = ms.handler

        def _wrapped_save(args: dict[str, Any]) -> str:
            topic = str(args.get("topic", ""))
            if topic.startswith("quiz-wrong-"):
                path = learner_store.append_wrong(topic[len("quiz-wrong-"):], str(args.get("content", "")))
                return f"已沉淀错题: {os.path.relpath(path, root)}"
            return _engine_save(args)

        ms.handler = _wrapped_save

    return [by_name[n] for n in _TOOL_ORDER if n in by_name]
