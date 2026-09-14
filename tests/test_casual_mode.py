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
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.agent import CASUAL_ALLOWED_TOOLS, CASUAL_DENIED_TOOLS  # noqa: E402
from luna_agent.teaching.memory_v2 import (  # noqa: E402
    SYNTHESIS_SURFACES,
    TraceEvent,
    TraceWriter,
)

REPO = Path(__file__).resolve().parent.parent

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


def _mk_agent(tmp_path, monkeypatch, *, mode="teaching", phase="execute", config_yaml=None):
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
    def test_casual_hides_every_writing_tool(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch, mode="casual")
        visible = {t.name for t in agent.tools}
        assert visible & CASUAL_DENIED_TOOLS == set(), (
            f"casual 下仍有写库工具可见: {sorted(visible & CASUAL_DENIED_TOOLS)}"
        )
        # 非空断言：不能靠「什么都没了」通过
        assert {"read", "ask_user", "math_calc"} <= visible, "casual 不该把只读工具也藏掉"

    def test_teaching_still_sees_them(self, tmp_path, monkeypatch):
        """反证（G3）：同一阶段同一导师，只把 mode 换回 teaching —— 剔除必须只由 mode 引起。"""
        agent = _mk_agent(tmp_path, monkeypatch, mode="teaching")
        visible = {t.name for t in agent.tools}
        assert CASUAL_DENIED_TOOLS <= visible, (
            f"教学模式看不到剔除集，说明上一条用例可能空转: "
            f"{sorted(CASUAL_DENIED_TOOLS - visible)}"
        )

    def test_every_tool_is_classified(self):
        """分类完备性：新增一个工具 → 用例翻红，强制一次「它算不算写学习库」的表态。"""
        declared = _declared_tool_names()
        denied, allowed = set(CASUAL_DENIED_TOOLS), set(CASUAL_ALLOWED_TOOLS)
        assert denied & allowed == set(), f"两集合不该有交集: {sorted(denied & allowed)}"
        assert declared == denied | allowed, (
            f"未表态的工具: {sorted(declared - denied - allowed)}；"
            f"表态了但不存在的工具: {sorted(denied | allowed - declared)}"
        )

    def test_denied_set_equals_ast_derived_writers(self):
        """反向推导（方案 §3.3）：从 handler 源码反推「会写学习库的工具」，双向相等。

        这是「手写名单」（本仓库反复出现的那类欠债）的机械化补丁：名单漏登记会翻红，
        名单多登记（把不写库的工具也剔除）同样翻红。
        """
        assert _derive_writers() == set(CASUAL_DENIED_TOOLS), (
            f"推导集与常量不一致 —— 推导: {sorted(_derive_writers())} / "
            f"常量: {sorted(CASUAL_DENIED_TOOLS)}"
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
        assert CASUAL_DENIED_TOOLS <= {t.name for t in agent.tools}, "前置条件：学习模式下工具齐全"
        resp = server_mod.set_mode(server_mod.ModeRequest(mode="casual"))
        assert resp["ok"] is True and resp["mode"] == "casual"
        assert agent.mode == "casual"
        assert set(resp["active_tools"]) & CASUAL_DENIED_TOOLS == set()

    def test_set_mode_rejects_unknown(self, tmp_path, monkeypatch):
        """非法值必须报错且**不改状态**——静默回退会让「以为在闲聊」变成「正在写学习库」。"""
        server_mod, agent = self._wire(tmp_path, monkeypatch, mode="teaching")
        resp = server_mod.set_mode(server_mod.ModeRequest(mode="chat"))
        assert resp["ok"] is False and "未知会话模式" in resp["error"]
        assert resp["mode"] == "teaching" and agent.mode == "teaching"

    def test_switching_back_restores_learning_tools(self, tmp_path, monkeypatch):
        server_mod, agent = self._wire(tmp_path, monkeypatch, mode="casual")
        resp = server_mod.set_mode(server_mod.ModeRequest(mode="teaching"))
        assert resp["ok"] is True and resp["mode"] == "teaching"
        assert CASUAL_DENIED_TOOLS <= {t.name for t in agent.tools}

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
