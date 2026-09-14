"""casual 会话模式（记忆门控）—— 门控 G1~G7 与其反证（2026-09-14）。

不变量（docs/记忆门控-casual模式方案.md §2）：

    mode == "casual" 的会话，**不得改变** memory/learner/<uid>/ 下任何文件的语义内容。

唯一允许项是 traces/casual/** 的追加 —— L1 不参与任何注入，保留它等于保留
「确实聊过」的可观测性，不构成污染。

为什么是「会话属性」而不是「导师属性」
------------------------------------
`tracer` / `profile` 是用 ADR #19 **用户层目录**构造的，跨导师共享；写库的代码挂在
agent 装配上，与「用哪个导师」无关。所以「把某个导师改成聊天角色」挡不住污染。

反证约定（本文件的核心纪律）
--------------------------
每条门控都配一条「若把门控改回原样，断言必须翻红」的对照用例 —— 否则不知道断言
是不是空转。三条对照分别落在：
  - G3：teaching 下 6 个剔除工具**必须可见**（`test_teaching_still_sees_them`）
  - G4/读取面：同轮数 teaching 会话**必须**产 chat 事件与正 event_count
    （`test_teaching_turns_do_land_in_the_synthesis_surface`）
  - G2：显式读取含 casual 的读取面时**必须**捞得到那条 casual 事件
    （`test_casual_event_is_reachable_when_asked`）——证明过滤是它被挡住的唯一原因
  - G1：teaching 下画像**确实被写过**（`test_teaching_path_does_write_profile`）——
    防「gate 写错 → 画像永不更新」这个比污染更隐蔽的退化
"""

import ast
import json
import os
import re
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.agent import (  # noqa: E402
    CASUAL_ALLOWED_TOOLS,
    CASUAL_DENIED_TOOLS,
    CASUAL_TEACHING_TOOLS,
    CASUAL_WRITE_TOOLS,
    strip_teaching_only,
    teaching_only_markers_balanced,
)
from luna_agent.teaching.memory_v2 import (  # noqa: E402
    SYNTHESIS_SURFACES,
    TraceEvent,
    TraceWriter,
)

REPO = Path(__file__).resolve().parent.parent

# luna 的白名单里**实际暴露**的剔除项（写库 6 + 出题/提问 3）。
# 语文/英语的出题工具（chinese_quiz / english_quiz）不在 luna 白名单内，teaching 下
# 也不可见 —— 想验证它们的门控，必须用 TestToolGate 里那条「把导师白名单换成全部
# 工具」的用例（否则是假通过）。
LUNA_DENIED_VISIBLE = {
    "ask_user", "math_problem", "code_quiz",                       # 出题 / 提问
    "memory_save", "teaching_skill_save", "quiz_start",            # 写库
    "quiz_answer", "quiz_review", "learning_path",
}

CASUAL_SUMMARY = "今晚聊了奥特曼和恐龙，纯闲聊"
CHAT_SUMMARY = "解了一元二次方程 x^2-5x+6=0"


# ---------------------------------------------------------------------------
# 工具替身与装配助手
# ---------------------------------------------------------------------------


class _FakeLLM:
    """只回文本、不调工具的最小 LLM 替身（照 tests/test_p1_absorption.py 的写法）。"""

    last_usage = None

    def __init__(self, text: str = "嗯，我在听。"):
        self.text = text
        self.prompts: list[str] = []

    def _record(self, messages):
        self.prompts.append(json.dumps(messages, ensure_ascii=False))

    def chat(self, messages, tools=None):
        self._record(messages)
        return self.text

    def chat_stream(self, messages, tools=None, **kw):
        from types import SimpleNamespace

        self._record(messages)
        delta = SimpleNamespace(content=self.text, reasoning_content=None, tool_calls=None)
        return iter([SimpleNamespace(choices=[SimpleNamespace(delta=delta)])])


def _mk_agent(tmp_path, monkeypatch, *, mode="teaching", phase="execute",
              style="luna", config_yaml=None):
    """隔离 agent_root 后构造 TeachingAgent（照 tests/test_elicitation.py 的隔离写法）。"""
    import luna_agent.teaching.agent as agent_mod

    monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    from luna_agent.teaching.agent import TeachingAgent

    if config_yaml is not None:
        cfg = tmp_path / "cfg.yaml"
        cfg.write_text(config_yaml, encoding="utf-8")
        config_path = str(cfg)
    else:
        config_path = str(tmp_path / "nonexistent.yaml")
    return TeachingAgent(
        project_root=str(tmp_path / "proj"),
        config_path=config_path,
        mode=mode,
        phase=phase,
        style=style,
        fresh=True,
    )


def _snapshot(root: Path) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    if not root.is_dir():
        return out
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            p = Path(dirpath, name)
            out[str(p.relative_to(root)).replace(os.sep, "/")] = p.read_bytes()
    return out


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _casual_event(summary=CASUAL_SUMMARY) -> TraceEvent:
    return TraceEvent(ts=time.strftime("%Y-%m-%dT%H:%M:%S"), event_type="user_msg",
                      surface="casual", summary=summary, detail={})


def _chat_event(summary=CHAT_SUMMARY) -> TraceEvent:
    return TraceEvent(ts=time.strftime("%Y-%m-%dT%H:%M:%S"), event_type="user_msg",
                      surface="chat", summary=summary, detail={})


def _sync_threads(monkeypatch):
    """把 agent 模块里的 Thread 换成同步执行（画像合成是后台线程，测试要确定性）。"""
    import luna_agent.teaching.agent as agent_mod

    class _Sync:
        def __init__(self, target=None, daemon=None, **_kw):
            self._target = target

        def start(self):
            if self._target is not None:
                self._target()

    monkeypatch.setattr(agent_mod.threading, "Thread", _Sync)


# ---------------------------------------------------------------------------
# 一、G3：工具可见性（含分类完备性与推导式双向相等）
# ---------------------------------------------------------------------------


class TestToolGate:
    """casual 剔除集 = 写库类 ∪ 出题/提问类（2026-09-14 起拆成两组）。"""

    def test_casual_hides_every_denied_tool(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, mode="casual")
        visible = {t.name for t in agent.tools}
        assert visible & CASUAL_DENIED_TOOLS == set(), (
            f"casual 下仍有被剔除的工具可见: {sorted(visible & CASUAL_DENIED_TOOLS)}"
        )
        # 非空断言：不能靠「什么都没了」通过
        assert {"read", "math_calc", "memory_search"} <= visible, "casual 不该把只读工具也藏掉"

    def test_all_denied_tools_are_filtered_even_when_persona_exposes_them(self, tmp_path, monkeypatch):
        """覆盖 luna 白名单之外的剔除项（chinese_quiz / english_quiz 属语文/英语导师）。

        造景办法：agent 构造完成后，把「导师白名单」换成**全部已声明工具** ——
        这样 luna 本来看不到的那些也进入可见集，一条差集断言就能覆盖整个剔除集。
        不这么做的话，用 luna 跑出来的用例对 chinese_quiz / english_quiz 是**假通过**：
        它们在 teaching 下本来就不可见，门控写错也测不出来。

        （把白名单换成全部工具必须在构造之后做：`_load_style` 会用 manifest 渲染人格段，
        构造期替换会让渲染路径拿到一个只有 tools 属性的假对象。）
        """

        class _AllToolsPersona:
            tools = sorted(_declared_tool_names())

        t_agent = _mk_agent(tmp_path, monkeypatch, mode="teaching")
        c_agent = _mk_agent(tmp_path, monkeypatch, mode="casual")
        for a in (t_agent, c_agent):
            monkeypatch.setattr(a, "_persona_manifest", lambda style: _AllToolsPersona())

        t_vis = {x.name for x in t_agent.tools}
        c_vis = {x.name for x in c_agent.tools}
        assert t_vis >= CASUAL_DENIED_TOOLS, (
            f"造景失败：teaching 下应能看见全部剔除项，缺 {sorted(CASUAL_DENIED_TOOLS - t_vis)}"
        )
        assert t_vis - c_vis == CASUAL_DENIED_TOOLS, (
            f"实际剔除 {sorted(t_vis - c_vis)}，应为 {sorted(CASUAL_DENIED_TOOLS)}"
        )
        assert c_vis, "casual 工具集不该为空"

    def test_teaching_still_sees_them(self, tmp_path, monkeypatch):
        """反证（G3）：把 mode 换回 teaching —— 剔除必须只由 mode 引起。"""
        agent = _mk_agent(tmp_path, monkeypatch, mode="teaching")
        visible = {t.name for t in agent.tools}
        assert CASUAL_DENIED_TOOLS & visible, (
            "教学模式看不到任何剔除集成员，说明门控用例可能空转"
        )

    def test_every_quiz_named_tool_is_gated(self):
        """命名启发式 tripwire：名字带 quiz / problem 的工具默认算「出题类」，必须被剔除。

        这条守卫的直接来由：2026-09-14 起草时只想到 math_problem / code_quiz，
        **漏了 chinese_quiz / english_quiz** —— 对语文/英语就成了错误承诺，与要修的
        bug 同类。「出题类」推不出来（它不写学习库），只能手工维护，所以补这道启发式。
        例外必须逐条登记原因，不许静默放过。
        """
        exemptions: dict[str, str] = {}
        suspects = {n for n in _declared_tool_names() if "quiz" in n or "problem" in n}
        # 比对**并集**：quiz_start / quiz_answer / quiz_review 名字带 quiz 但属写库集，
        # 它们同样必须被剔除 —— 只比对出题集会漏掉这一类。
        missed = suspects - set(CASUAL_DENIED_TOOLS) - set(exemptions)
        assert missed == set(), f"名字像出题工具但未纳入 casual 剔除: {sorted(missed)}"

    def test_teaching_set_is_real_and_disjoint(self):
        """出题集必须是真实工具名，且与写库集不重叠（重叠说明分类有误）。"""
        assert CASUAL_TEACHING_TOOLS & CASUAL_WRITE_TOOLS == set()
        declared = _declared_tool_names()
        assert CASUAL_TEACHING_TOOLS <= declared, (
            f"出题集里有不存在的工具: {sorted(CASUAL_TEACHING_TOOLS - declared)}"
        )
        assert CASUAL_DENIED_TOOLS == CASUAL_WRITE_TOOLS | CASUAL_TEACHING_TOOLS

    def test_every_tool_is_classified(self):
        """分类完备性：新增一个工具 → 用例翻红，强制一次「算不算写库/出题」的表态。"""
        declared = _declared_tool_names()
        denied, allowed = set(CASUAL_DENIED_TOOLS), set(CASUAL_ALLOWED_TOOLS)
        assert denied & allowed == set(), f"两集合不该有交集: {sorted(denied & allowed)}"
        assert declared == denied | allowed, (
            f"未表态的工具: {sorted(declared - denied - allowed)}；"
            f"表态了但不存在的工具: {sorted(denied | allowed - declared)}"
        )

    def test_write_set_equals_ast_derived_writers(self):
        """反向推导（方案 §3.3）：从 handler 源码反推「会写学习库的工具」，双向相等。

        这是「手写名单」（本仓库反复出现的那类欠债）的机械化补丁：名单漏登记会翻红，
        名单多登记（把不写库的工具也剔除）同样翻红。
        **比对的是 CASUAL_WRITE_TOOLS 而不是并集** —— 出题集不写库，
        纳进来会让这条断言永远无法通过，那就成了假守卫。
        """
        assert _derive_writers() == set(CASUAL_WRITE_TOOLS), (
            f"推导集与常量不一致 —— 推导: {sorted(_derive_writers())} / "
            f"常量: {sorted(CASUAL_WRITE_TOOLS)}"
        )


# --- AST 推导（测试自用，不进生产代码）-------------------------------------

_STORE_BASES = {"learner_store", "skill_store", "memory_store", "tracer", "profile"}
_WRITE_METHODS = {
    "save", "save_json", "append", "append_wrong", "append_chain_run",
    "write", "write_text", "record_skill", "hit_skill", "update",
}


def _declared_tool_names() -> set[str]:
    """从 engine/tools.py 与 teaching/tools.py 的 Tool(name=...) 取全部工具名。"""
    names: set[str] = set()
    for rel in ("engine/tools.py", "teaching/tools.py"):
        tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == "Tool":
                for kw in node.keywords:
                    if kw.arg == "name" and isinstance(kw.value, ast.Constant):
                        names.add(kw.value.value)
    return names


def _mentions_store(expr) -> bool:
    return any(isinstance(n, ast.Name) and n.id in _STORE_BASES for n in ast.walk(expr))


def _handler_writes(fn) -> bool:
    """该函数（含其内的嵌套闭包）是否真的写 learner/skill/memory 存储。

    两条判据：
      1. `store.<写方法>(...)` —— 直接写（如 learner_store.save_json）
      2. `open(<受 store 污染的局部变量>, "w"/"a"/...)` —— 间接写
         （quiz_start 的会话落盘就是 `session_path = learner_store.quiz_session_path`
          然后 `open(session_path, "w")`；不看污染传播就会漏掉它）
    """
    tainted: set[str] = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and _mentions_store(node.value):
            tainted.update(t.id for t in node.targets if isinstance(t, ast.Name))
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            base = node.func.value
            if isinstance(base, ast.Name) and base.id in _STORE_BASES \
                    and node.func.attr in _WRITE_METHODS:
                return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "open" and len(node.args) >= 2 \
                and isinstance(node.args[1], ast.Constant) \
                and isinstance(node.args[1].value, str) \
                and any(c in node.args[1].value for c in "wax+"):
            target = node.args[0]
            if isinstance(target, ast.Name) and target.id in tainted:
                return True
    return False


def _derive_writers() -> set[str]:
    """推导「handler 会写学习库」的工具名集合。

    只覆盖 handler 是**本模块内定义**的函数或工厂（handler=<LocalFunc> / <Factory>(...)）；
    `handler=<导入函数>` 与 `handler=lambda ...` 无法在此推导 —— 它们全部落在
    CASUAL_ALLOWED_TOOLS（由 test_every_tool_is_classified 强制表态）。
    """
    out: set[str] = set()
    for rel in ("engine/tools.py", "teaching/tools.py"):
        tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
        defs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "Tool"):
                continue
            kw = {k.arg: k.value for k in node.keywords}
            name, handler = kw.get("name"), kw.get("handler")
            if not isinstance(name, ast.Constant):
                continue
            target = None
            if isinstance(handler, ast.Name) and handler.id in defs:
                target = defs[handler.id]
            elif isinstance(handler, ast.Call) and isinstance(handler.func, ast.Name) \
                    and handler.func.id in defs:
                target = defs[handler.func.id]  # 工厂：扫它整体（含返回的闭包）
            if target is not None and _handler_writes(target):
                out.add(name.value)
    return out


# ---------------------------------------------------------------------------
# 二、读取面：casual 不进画像合成（G4 的结构性一半）
# ---------------------------------------------------------------------------


class TestSynthesisSurface:
    def test_casual_is_not_a_synthesis_surface(self):
        assert "casual" not in SYNTHESIS_SURFACES

    def test_default_read_excludes_casual(self, tmp_path):
        w = TraceWriter(str(tmp_path))
        w.append(_casual_event())
        w.append(_chat_event())
        assert [e["summary"] for e in w.recent_events()] == [CHAT_SUMMARY]
        assert w.event_count() == 1, "casual 事件不该计入合成阈值的事件数"
        assert len(w.read_surface("casual", _today())) == 1, "但它在 casual 表面上必须还在"

    def test_casual_event_is_reachable_when_asked(self, tmp_path):
        """反证（G2）：显式指定读取面时 casual 事件**捞得到** —— 所以挡住它的只能是过滤。"""
        w = TraceWriter(str(tmp_path))
        w.append(_casual_event())
        got = w.recent_events(surfaces=["chat", "casual"])
        assert [e["summary"] for e in got] == [CASUAL_SUMMARY], (
            "采集侧挡不住读取侧：显式读取必须能捞到 → _synthesize_profile 的过滤才是关键"
        )


# ---------------------------------------------------------------------------
# 三、G1 + G2：画像合成
# ---------------------------------------------------------------------------


class TestProfileGate:
    def _prompt_to_llm(self, agent) -> str:
        fake = _FakeLLM()
        agent.llm = fake
        return fake

    def test_casual_produces_no_profile(self, tmp_path, monkeypatch):
        """G1 本体：**casual 会话不做画像合成** —— 与事件放在哪个表面无关。

        这里刻意用 tracer.append 直写 `chat` 表面（模拟「白天上过课，晚上切闲聊」）：
        若只用 _trace_event，事件会落 casual/、event_count 归零，用例就会**靠
        G2 的读取面排除**而通过 —— 那样它根本没在测 G1（首版就是这么空转的）。
        """
        agent = _mk_agent(tmp_path, monkeypatch, mode="casual")
        for _ in range(25):
            agent.tracer.append(_chat_event())  # 合成读取面里的合法教学事件
        assert agent.tracer.event_count() >= agent.profile_threshold, "前置条件：读取面事件已达标"
        fake = self._prompt_to_llm(agent)
        _sync_threads(monkeypatch)
        agent._maybe_synthesize_profile()
        assert fake.prompts == [], "casual 下不该发起画像合成（G1）"
        assert not Path(agent.profile.path).is_file(), "casual 不该写出 learner-profile.md"

    def test_teaching_path_does_write_profile(self, tmp_path, monkeypatch):
        """反证（G1 的另一侧）：教学模式 + 事件数达标 → 画像**确实被写过**。

        这条专防「gate 写错 → 画像永不更新」——那比污染更隐蔽（教学静默退化）。
        """
        agent = _mk_agent(tmp_path, monkeypatch, mode="teaching")
        for _ in range(agent.profile_threshold):
            agent._trace_event("user_msg", CHAT_SUMMARY)
        assert agent.tracer.event_count() >= agent.profile_threshold
        fake = self._prompt_to_llm(agent)
        _sync_threads(monkeypatch)
        agent._maybe_synthesize_profile()
        assert fake.prompts, "教学模式下达阈值应触发画像合成"
        assert Path(agent.profile.path).is_file()
        assert Path(agent.profile.path).read_text(encoding="utf-8").strip() != ""

    def test_casual_events_never_enter_the_prompt(self, tmp_path, monkeypatch):
        """G2 本体：即使把含 casual 的读取面喂进来，合成的输入也不含 casual 内容。"""
        agent = _mk_agent(tmp_path, monkeypatch, mode="teaching")
        agent.tracer.append(_casual_event())
        agent.tracer.append(_chat_event())
        mixed = agent.tracer.recent_events(surfaces=["chat", "casual"], n=30)
        assert CASUAL_SUMMARY in json.dumps(mixed, ensure_ascii=False), "前置条件不成立"

        fake = self._prompt_to_llm(agent)
        agent._synthesize_profile(mixed, event_count=len(mixed))
        assert fake.prompts, "应当发起了合成"
        assert CASUAL_SUMMARY not in fake.prompts[0], "casual 内容漏进了画像合成输入（G2 失效）"
        assert CHAT_SUMMARY in fake.prompts[0], "教学事件必须保留 —— 不能把过滤写成全灭"

    def test_config_switches_are_live(self, tmp_path, monkeypatch):
        """§6 死配置接线：这三个开关此前声明了但零读取（关掉毫无效果）。"""
        agent = _mk_agent(tmp_path, monkeypatch, config_yaml=(
            "profile:\n  enabled: false\n  threshold: 7\ntraces:\n  enabled: false\n  keep_days: 3\n"
        ))
        assert agent.profile_enabled is False
        assert agent.profile_threshold == 7
        assert agent.traces_enabled is False
        assert agent.traces_keep_days == 3
        # 消费点真的读了它们，而不是读了个寂寞
        agent._trace_event("user_msg", CHAT_SUMMARY)
        assert agent.tracer.event_count() == 0, "traces.enabled=false 应当真的不落盘"
        for _ in range(30):
            agent._trace_event("user_msg", CHAT_SUMMARY)
        fake = self._prompt_to_llm(agent)
        agent._maybe_synthesize_profile()
        assert fake.prompts == [], "profile.enabled=false 应当真的不合成"


# ---------------------------------------------------------------------------
# 四、G4 / G6 / G7：多轮端到端 —— 学习库零变化
# ---------------------------------------------------------------------------


class TestCasualWritesNothing:
    def _run_turns(self, agent, turns: int, text: str) -> None:
        agent.llm = _FakeLLM(text)
        for i in range(turns):
            agent.chat(f"随便聊聊 {i}")

    def test_casual_turns_leave_learning_store_untouched(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, mode="casual", phase="plan")
        learner = Path(agent.tracer.base)
        # 先造一份「已经是学习态」的底，用来证明 casual 不动它
        agent.skill_store.record_skill("一元二次方程", "先用判别式判断根的情况")
        Path(agent.profile.path).write_text("# 旧画像\n弱项：注意力\n", encoding="utf-8")
        before = _snapshot(learner)
        assert before, "前置条件：学习库应有底"

        self._run_turns(agent, 3, "嗯，我在听。")
        after = _snapshot(learner)

        touched = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
        illegal = {k for k in touched if not k.startswith("traces/casual/")}
        assert illegal == set(), f"casual 会话改动了学习库（不变量被破坏）: {sorted(illegal)}"

        casual_files = [k for k in after if k.startswith("traces/casual/")]
        assert casual_files, "casual 事件应落 traces/casual/（保留可观测性）"
        for rel in casual_files:
            for line in after[rel].decode("utf-8").splitlines():
                if line.strip():
                    assert json.loads(line)["surface"] == "casual"
        assert agent.tracer.event_count() == 0, "casual 事件不该进入合成读取面"

    def test_teaching_turns_do_land_in_the_synthesis_surface(self, tmp_path, monkeypatch):
        """反证（G4/读取面）：同轮数教学模式 → 事件落 traces/chat/ 且 event_count > 0。"""
        agent = _mk_agent(tmp_path, monkeypatch, mode="teaching", phase="plan")
        before = _snapshot(Path(agent.tracer.base))
        self._run_turns(agent, 3, "嗯，我在听。")
        after = _snapshot(Path(agent.tracer.base))
        touched = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
        assert touched, "教学会话必须留下轨迹（否则前一条用例可能空转）"
        assert all(k.startswith("traces/chat/") for k in touched), sorted(touched)
        assert agent.tracer.event_count() > 0

    def test_casual_does_not_count_skill_hits(self, tmp_path, monkeypatch):
        """G6：hit_skill 会写 teaching-skills.json —— 闲聊不该计命中。"""
        for mode, expect in (("casual", 0), ("teaching", 1)):
            sub = tmp_path / mode
            sub.mkdir()
            agent = _mk_agent(sub, monkeypatch, mode=mode, phase="plan")
            agent.skill_store.record_skill("一元二次方程", "先用判别式判断根的情况")
            self._run_turns(agent, 1, "关于一元二次方程，我们先看判别式")
            card = agent.skill_store.list_active_skills()[0]
            assert card["hit_count"] == expect, f"mode={mode} 命中数应为 {expect}"

    def test_casual_does_not_write_chain_runs(self, tmp_path, monkeypatch):
        """G7：chain-runs.json 属学习库。"""
        from types import SimpleNamespace

        for mode, expect in (("casual", False), ("teaching", True)):
            sub = tmp_path / mode
            sub.mkdir()
            agent = _mk_agent(sub, monkeypatch, mode=mode, phase="execute")
            agent._chain = SimpleNamespace(
                chain=SimpleNamespace(id="c1", name="测试链路"), active=True
            )
            agent._on_chain_end([{"started_at": "2026-09-14T10:00:00"}])
            runs = Path(agent.learner.base) / "chain-runs.json"
            assert runs.is_file() is expect, f"mode={mode} chain-runs.json 存在性应为 {expect}"


# ---------------------------------------------------------------------------
# 五、模式切换与持久化
# ---------------------------------------------------------------------------


class TestModeSwitch:
    def test_default_is_teaching(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch)
        assert agent.mode == "teaching"
        assert "当前模式：闲聊" not in agent.system_prompt

    def test_unknown_mode_raises(self, tmp_path, monkeypatch):
        with pytest.raises(ValueError):
            _mk_agent(tmp_path, monkeypatch, mode="chat")
        agent = _mk_agent(tmp_path, monkeypatch)
        with pytest.raises(ValueError):
            agent.set_mode("casual-ish")

    def test_set_mode_rebuilds_prompt_and_drops_skills(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, mode="teaching")
        assert "## 技能：math-tutor" in agent.system_prompt, "前置条件：教学模式注入了技能正文"
        agent.set_mode("casual")
        assert agent.mode == "casual"
        assert "当前模式：闲聊" in agent.system_prompt  # G5：模式段
        assert "## 技能：math-tutor" not in agent.system_prompt  # G5：不注入教学技能
        assert "沉淀反思" not in agent.system_prompt
        agent.set_mode("teaching")
        assert agent.mode == "teaching"
        assert "当前模式：闲聊" not in agent.system_prompt

    def test_set_mode_is_idempotent(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, mode="casual")
        agent.set_mode("casual")  # 不抛、不重复记事件
        events = agent.tracer.read_surface("casual", _today())
        assert [e["event_type"] for e in events] == []

    def test_autosave_carries_mode(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, mode="casual", phase="plan")
        agent.messages = [{"role": "user", "content": "聊聊"}]
        agent._autosave()
        data = agent._session_mgr.load_autosave(agent.style)
        assert data is not None and data.get("mode") == "casual"

    def test_mode_survives_restore(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, mode="casual", phase="plan")
        agent.messages = [{"role": "user", "content": "聊聊"}]
        agent._autosave()

        # 同 agent_root 再构造一个（fresh=False → 走 _autorestore）
        from luna_agent.teaching.agent import TeachingAgent

        again = TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            phase="plan",
            fresh=False,
        )
        assert again.mode == "casual", "casual 模式应随 autosave 恢复（否则重启静默退回教学）"
        assert again.style == agent.style

    def test_autosave_legacy_payload_without_mode_falls_back(self, tmp_path, monkeypatch):
        """老 autosave 没有 mode 字段 → 回落 teaching（不因缺字段而崩，也不误判成 casual）。"""
        agent = _mk_agent(tmp_path, monkeypatch, mode="teaching", phase="plan")
        agent.messages = [{"role": "user", "content": "聊聊"}]
        agent._autosave()
        path = Path(agent._session_mgr._style_dir(agent.style)) / "autosave.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("mode", None)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

        from luna_agent.teaching.agent import TeachingAgent

        again = TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            phase="plan",
            fresh=False,
        )
        assert again.mode == "teaching"

    def test_sqlite_autosave_carries_mode(self, tmp_path):
        from luna_agent.teaching.session import SqliteSessionBackend

        mgr = SqliteSessionBackend(str(tmp_path), db=str(tmp_path / "meter.db"), user_id="u1")
        msgs = [{"role": "user", "content": "你好"}]
        mgr.save_autosave(msgs, "luna", "plan", title="滚动", mode="casual")
        data = mgr.load_autosave("luna")
        assert data is not None and data["mode"] == "casual"
        # 切回 teaching 必须能覆盖（去重比对里带了 mode，否则消息未变会跳过写库）
        mgr.save_autosave(msgs, "luna", "plan", title="滚动", mode="teaching")
        assert mgr.load_autosave("luna")["mode"] == "teaching"


class TestRebuildInheritsMode:
    """agent 重建（切模型 / 切项目 / 换 Ollama）必须继承 mode —— 否则静默退回教学。

    「重建」的机械判据：`_build_agent(...)` 调用里 `style=` 是一个**属性访问**
    （`old.style` / `ag.style`，即从既有 agent 取值）；全新创建传的是常量
    （`style=None`）或局部变量 —— 那些走默认 teaching，正确。
    """

    def test_every_build_agent_call_with_phase_also_passes_mode(self):
        tree = ast.parse((REPO / "server.py").read_text(encoding="utf-8"))
        rebuilds, offenders = [], []
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "_build_agent"):
                continue
            kw = {k.arg: k.value for k in node.keywords}
            if not isinstance(kw.get("style"), ast.Attribute):
                continue  # 全新创建，不是重建
            rebuilds.append(node.lineno)
            if "mode" not in kw:
                offenders.append(node.lineno)
        assert rebuilds, "没找到任何重建调用 —— 判据可能已失效（server.py 结构变了？）"
        assert offenders == [], (
            f"server.py 这些重建调用丢了 mode（重建后静默退回 teaching）: 行 {offenders}"
        )


class TestServerModeApi:
    """/api/mode 与 /api/info.mode —— 前端开关的服务端契约。

    用**真 agent**（同一个 _mk_agent）+ monkeypatch get_agent，而不是 Mock：
    端到端的价值就在于「前端点一下」真的减少了可见工具，Mock 会把这条覆盖掉。
    """

    def _wire(self, tmp_path, monkeypatch, mode="teaching"):
        import luna_agent.server as server_mod

        agent = _mk_agent(tmp_path, monkeypatch, mode=mode, phase="execute")
        monkeypatch.setattr(server_mod, "get_agent", lambda: agent)
        return server_mod, agent

    def test_info_exposes_mode(self, tmp_path, monkeypatch):
        """前端刷新后靠 /api/info.mode 恢复开关位置——漏了这个字段开关会一直弹回「学习」。"""
        server_mod, _agent = self._wire(tmp_path, monkeypatch, mode="casual")
        assert server_mod.info()["mode"] == "casual"

    def test_set_mode_switches_and_hides_writing_tools(self, tmp_path, monkeypatch):
        """响应里的 active_tools 是前端判断「工具真的少了」的依据。"""
        server_mod, agent = self._wire(tmp_path, monkeypatch, mode="teaching")
        before = {x.name for x in agent.tools}
        assert CASUAL_DENIED_TOOLS & before == LUNA_DENIED_VISIBLE, (
            f"前置条件：luna 在学习模式下应暴露这 9 项，实际 {sorted(CASUAL_DENIED_TOOLS & before)}"
        )
        resp = server_mod.set_mode(server_mod.ModeRequest(mode="casual"))
        assert resp["ok"] is True and resp["mode"] == "casual"
        assert agent.mode == "casual"
        after = {x.name for x in agent.tools}
        assert set(resp["active_tools"]) == after, "响应里的 active_tools 必须等于真实可见集"
        assert before - after == LUNA_DENIED_VISIBLE, f"实际剔除 {sorted(before - after)}"

    def test_set_mode_rejects_unknown(self, tmp_path, monkeypatch):
        """非法值必须报错且**不改状态**——静默回退会让「以为在闲聊」变成「正在写学习库」。"""
        server_mod, agent = self._wire(tmp_path, monkeypatch, mode="teaching")
        resp = server_mod.set_mode(server_mod.ModeRequest(mode="chat"))
        assert resp["ok"] is False and "未知会话模式" in resp["error"]
        assert resp["mode"] == "teaching" and agent.mode == "teaching"

    def test_switching_back_restores_learning_tools(self, tmp_path, monkeypatch):
        server_mod, agent = self._wire(tmp_path, monkeypatch, mode="casual")
        casual = {x.name for x in agent.tools}
        assert CASUAL_DENIED_TOOLS & casual == set(), "前置条件：聊天模式下应一项不剩"
        resp = server_mod.set_mode(server_mod.ModeRequest(mode="teaching"))
        assert resp["ok"] is True and resp["mode"] == "teaching"
        teaching = {x.name for x in agent.tools}
        assert teaching - casual == LUNA_DENIED_VISIBLE, f"实际恢复 {sorted(teaching - casual)}"

    def test_mode_roundtrip_over_http(self, tmp_path, monkeypatch):
        """走真实 HTTP 栈：确认路由已注册、请求模型字段名对得上、响应可序列化。

        这条防的是「函数改对了但忘了 @app.post」——直调函数测不出来。
        """
        import json

        from fastapi.testclient import TestClient

        server_mod, agent = self._wire(tmp_path, monkeypatch, mode="teaching")
        client = TestClient(server_mod.app)
        r = client.post("/api/mode", json={"mode": "casual"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True and body["mode"] == "casual"
        assert json.dumps(body, ensure_ascii=False), "响应须可 JSON 序列化"
        assert "memory_save" not in body["active_tools"]
        # 非法值经 HTTP 也必须是「错误响应」而不是 500
        bad = client.post("/api/mode", json={"mode": "nope"})
        assert bad.status_code == 200 and bad.json()["ok"] is False


class TestTeachingOnlyStripping:
    """prompts/system.md 的「教学法」标记与剥离（结构层）。"""

    def test_block_and_inline_are_both_stripped(self):
        src = "保留A<!-- teaching-only -->砍掉我<!-- /teaching-only -->保留B"
        assert strip_teaching_only(src) == "保留A保留B"
        src2 = "# 保留\n\n<!-- teaching-only -->\n# 教学原则\n1. 提问\n<!-- /teaching-only -->\n\n# 也保留\n"
        out = strip_teaching_only(src2)
        assert "教学原则" not in out and "提问" not in out
        assert "保留" in out and "也保留" in out

    def test_unclosed_marker_keeps_content(self):
        """宽容策略：标记没闭合时**不删内容** —— 宁可多注入，也不静默丢掉人物底座。

        闭合性由 test_prompt_files_markers_are_balanced 在测试里翻红，不在运行时猜。
        """
        src = "开头<!-- teaching-only -->这段没有闭合标记"
        assert "这段没有闭合标记" in strip_teaching_only(src)

    def test_empty_input(self):
        assert strip_teaching_only("") == ""

    def test_prompt_files_markers_are_balanced(self):
        for p in sorted((REPO / "prompts").glob("*.md")):
            text = p.read_text(encoding="utf-8")
            assert teaching_only_markers_balanced(text), f"{p.name}: teaching-only 标记不成对"

    def test_stripped_text_has_no_leftover_marker(self):
        for p in sorted((REPO / "prompts").glob("*.md")):
            out = strip_teaching_only(p.read_text(encoding="utf-8"))
            assert "teaching-only" not in out, f"{p.name}: 剥离后仍残留标记"


class TestCasualPromptContract:
    """端到端：真的建 agent、真的读 prompts/ 下的文件，比对两种模式的 system prompt。"""

    def test_casual_prompt_drops_teaching_method(self, tmp_path, monkeypatch):
        """用户观测到的「闲聊时导师还在提问」= system.md 的教学原则 3 仍在注入。"""
        p = _mk_agent(tmp_path, monkeypatch, mode="casual").system_prompt
        for kw in ("Socratic", "先提问启发", "不直接给答案", "选择题必须用",
                   "闲聊适度", "主线围绕学习主题", "场景话术", "# 教学原则",
                   "知识边界与工具", "开讲前回顾学生画像", "分层讲解"):
            assert kw not in p, f"casual 提示里仍有教学法内容: {kw}"
        # 「可用工具：…」是 phases.md 里按「项目教学/学科教学」写死的手写清单，
        # casual 下既不属于任何一档、又会广告被隐藏的工具（memory_save 就在里面）→ 全部剥离。
        assert "可用工具：" not in p, "casual 仍注入了阶段的手写工具清单（会广告已隐藏工具）"

    def test_casual_prompt_keeps_persona_base(self, tmp_path, monkeypatch):
        """剥离不能过头：人物底座必须在，否则人格/口吻全塌。"""
        p = _mk_agent(tmp_path, monkeypatch, mode="casual").system_prompt
        for kw in ("# 教学人格", "# 人格纪律", "第一人称", "保留神秘感",
                   "你就是一个真实的教师", "不编造知识点", "阶段/权限/快照"):
            assert kw in p, f"casual 提示丢了人物底座: {kw}"

    def test_teaching_prompt_keeps_everything(self, tmp_path, monkeypatch):
        """反证：teaching 模式必须仍是**未剥离**的全量总纲（剥过头会在这里翻红）。"""
        p = _mk_agent(tmp_path, monkeypatch, mode="teaching").system_prompt
        for kw in ("Socratic", "选择题必须用", "闲聊适度", "# 教学原则",
                   "# 知识边界与工具", "# 教学互动"):
            assert kw in p, f"teaching 提示被误剥离: {kw}"

    def test_casual_prompt_declares_the_contract(self, tmp_path, monkeypatch):
        """结构层之外还要有声明层：明确说「本模式不做教学法」。"""
        p = _mk_agent(tmp_path, monkeypatch, mode="casual").system_prompt
        assert "本模式不做教学法" in p
        assert "不主动提问考察" in p
        assert "用中文回答" in p, "教学原则 5（中文）被一并剥离，需在契约段补回"

    def test_no_marker_reaches_the_model(self, tmp_path, monkeypatch):
        """标记是给人读的结构信息，**两种模式都不许**进上下文。

        实测漏过一次：teaching 走的是「原样注入」，`<!-- teaching-only -->` 直接出现在
        模型看到的 system prompt 里 —— 白占 token，还可能被当成一条指令解读。
        """
        for mode in ("teaching", "casual"):
            sub = tmp_path / mode
            sub.mkdir()
            p = _mk_agent(sub, monkeypatch, mode=mode, phase="plan").system_prompt
            assert "teaching-only" not in p, f"{mode} 的提示里混进了标记注释"

    def test_casual_prompt_does_not_advertise_hidden_tools(self, tmp_path, monkeypatch):
        """人格段的「工具白名单」必须用生效工具集，不能打印 manifest 原始清单。"""
        p = _mk_agent(tmp_path, monkeypatch, mode="casual").system_prompt
        line = next((ln for ln in p.splitlines() if ln.strip().startswith("工具白名单：")), "")
        assert line, "前置条件：人格段应含工具白名单行"
        advertised = set(line.strip().removeprefix("工具白名单：").split("（")[0].split("/"))
        advertised = {x.strip() for x in advertised}
        leaked = advertised & CASUAL_DENIED_TOOLS
        assert leaked == set(), f"casual 提示广告了已隐藏的工具: {sorted(leaked)}"

    def test_teaching_prompt_advertises_writing_tools(self, tmp_path, monkeypatch):
        """反证（同上）：teaching 下写库工具本来就该被广告。"""
        p = _mk_agent(tmp_path, monkeypatch, mode="teaching", phase="execute").system_prompt
        line = next((ln for ln in p.splitlines() if ln.strip().startswith("工具白名单：")), "")
        assert "memory_save" in line, "教学模式该广告 memory_save（否则说明过滤被用错了地方）"

    def test_casual_does_not_inject_l4_skill_cards(self, tmp_path, monkeypatch):
        """G5 原先只 gate 了 prompts/skills/*.md，**漏了 L4 技能卡**（另一条来源）。"""
        results = {}
        for mode in ("casual", "teaching"):
            sub = tmp_path / mode
            sub.mkdir()
            a = _mk_agent(sub, monkeypatch, mode=mode, phase="execute")
            a.skill_store.record_skill("一元二次方程", "先用判别式判断根的情况", evidence="当场做对")
            results[mode] = a._build_system_prompt()
        assert "教学技能卡" not in results["casual"], "casual 仍注入了 L4 教学技能卡"
        assert "教学技能卡" in results["teaching"], "教学模式该注入技能卡（反证）"


class TestChainClearedOnCasual:
    """活跃链路 × casual：环节白名单可能只含被剔除的工具 → 可见工具归零（已复现）。"""

    def _with_chain(self, tmp_path, monkeypatch, mode="teaching"):
        from luna_agent.engine.orchestration import load_chain_yaml

        a = _mk_agent(tmp_path, monkeypatch, mode=mode, phase="execute")
        a.set_chain(load_chain_yaml(str(REPO / "chains" / "review-srs.yaml")))
        return a

    def test_reproduces_the_empty_toolset(self, tmp_path, monkeypatch):
        """先把故障本身钉住：s1 白名单 [quiz_review]，而它在 casual 被剔除。"""
        a = self._with_chain(tmp_path, monkeypatch, mode="casual")
        assert a._chain.current().tools == ["quiz_review"]
        assert [t.name for t in a.tools] == [], "前置条件：casual 下该环节应无工具可用"

    def test_set_mode_casual_clears_chain(self, tmp_path, monkeypatch):
        a = _mk_agent(tmp_path, monkeypatch, mode="teaching", phase="execute")
        from luna_agent.engine.orchestration import load_chain_yaml

        a.set_chain(load_chain_yaml(str(REPO / "chains" / "review-srs.yaml")))
        assert a.chain_status() is not None
        a.set_mode("casual")
        assert a.chain_status() is None, "切到 casual 应自动退出链路"
        assert "教学链路" not in a.system_prompt, "环节指令不该再注入"

    def test_set_mode_teaching_does_not_resurrect_chain(self, tmp_path, monkeypatch):
        a = self._with_chain(tmp_path, monkeypatch, mode="teaching")
        a.set_mode("casual")
        a.set_mode("teaching")
        assert a.chain_status() is None, "链路是单向退出的（进 casual 即卸载），不该复活"

    def test_api_reports_chain_cleared(self, tmp_path, monkeypatch):
        """退出链路不能是静默副作用 —— /api/mode 要把这个事实回传前端。"""
        import luna_agent.server as server_mod

        a = _mk_agent(tmp_path, monkeypatch, mode="teaching", phase="execute")
        from luna_agent.engine.orchestration import load_chain_yaml

        a.set_chain(load_chain_yaml(str(REPO / "chains" / "review-srs.yaml")))
        monkeypatch.setattr(server_mod, "get_agent", lambda: a)
        resp = server_mod.set_mode(server_mod.ModeRequest(mode="casual"))
        assert resp["ok"] is True and resp["chain_cleared"] is True
        # 没链路时不该谎报 True
        resp2 = server_mod.set_mode(server_mod.ModeRequest(mode="teaching"))
        resp3 = server_mod.set_mode(server_mod.ModeRequest(mode="casual"))
        assert resp3["chain_cleared"] is False
        del resp2
class TestUserFacingCopy:
    """界面文案的两条不变量（2026-09-14 的机械化补丁）。

    这两条都属「没人会去核对」的缺陷类型：改错了界面上看不出来，
    而它说的恰恰是用户唯一能据以判断「我的数据安不安全」的话。
    """

    # 对「隐藏了哪些工具」的越界承诺。casual 实际只剔除 CASUAL_DENIED_TOOLS，
    # 算/判类（math_calc / math_verify / chinese_verify / english_verify）仍然可用。
    OVERCLAIMS = ("教学工具已隐藏", "教学工具不可用", "教学工具均已隐藏",
                  "教学工具全部隐藏")

    @staticmethod
    def _strip_comments(src: str) -> str:
        """去掉注释后再查——注释里可能引用旧文案作说明，那是允许的。"""
        src = re.sub(r"\{/\*.*?\*/\}", "", src, flags=re.S)   # JSX 注释 {/* ... */}
        src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)         # 块注释
        src = re.sub(r"(?<!:)//[^\n]*", "", src)                  # 行注释（不误伤 http://）
        return src

    def test_no_overclaim_about_hidden_tools(self):
        """全前端扫一遍：任何用户可见文案都不许说「教学工具已隐藏」这类越界承诺。"""
        offenders: list[str] = []
        for p in sorted((REPO / "frontend/src").rglob("*.ts*")):
            code = self._strip_comments(p.read_text(encoding="utf-8"))
            for kw in self.OVERCLAIMS:
                if kw in code:
                    offenders.append(f"{p.relative_to(REPO)}: {kw}")
        assert offenders == [], (
            f"文案对工具可见性做了超出实现的承诺: {offenders} —— "
            f"casual 实际只剔除 CASUAL_DENIED_TOOLS"
        )

    def test_learner_facing_copy_uses_one_term(self):
        """面向学生的界面里，同一概念只用一套用词（本项目定为「学情」）。

        原状是三套并存：提示条「学习库」/ tooltip「学情」/ placeholder「学习记录」。
        内部术语（画像/教法卡 = learner-profile.md / teaching-skills.json）也不该外泄。
        """
        code = self._strip_comments((REPO / "frontend/src/pages/LearnPage.tsx")
                                   .read_text(encoding="utf-8"))
        for bad in ("学习库", "学习记录", "教法卡", "画像"):
            assert bad not in code, (
                f"面向学生的 LearnPage 里出现了内部/同义术语「{bad}」——统一用「学情」"
            )
        assert "学情" in code, "「学情」是选定用词，改动后不该消失"


class TestCopyMatchesToolGate:
    """文案与门控必须同向：界面承诺「不会出题考你」，出题工具就必须真被剔除。

    这是「文案说 A、实现做 B」那类缺陷的结构性防线 —— 只改文案不挡工具（或反过来）
    都会在这里翻红。
    """

    def test_promised_prohibitions_are_backed_by_the_gate(self):
        code = TestUserFacingCopy._strip_comments(
            (REPO / "frontend/src/pages/LearnPage.tsx").read_text(encoding="utf-8"))
        if "不会出题考你" in code:
            # 承诺了「不出题」→ 所有出题类工具必须在剔除集里
            for tool in ("math_problem", "code_quiz", "chinese_quiz", "english_quiz"):
                assert tool in CASUAL_DENIED_TOOLS, (
                    f"文案承诺「不出题考你」，但 {tool} 未被剔除 —— 承诺说了假话"
                )
        if "不考你" in code:
            assert "ask_user" in CASUAL_DENIED_TOOLS, (
                "文案承诺「不考你」，但 ask_user（弹选项卡考察的载体）未被剔除"
            )

    def test_kept_computing_tools_are_not_denied(self):
        """反向：算/判类留在可见集里（闲聊里「我算得对吗」属正常对话）。"""
        for tool in ("math_calc", "math_verify", "chinese_verify", "english_verify"):
            assert tool in CASUAL_ALLOWED_TOOLS, f"{tool} 不该被剔除"
            assert tool not in CASUAL_DENIED_TOOLS

