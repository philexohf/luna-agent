"""P2 吸收测试（v2.27）：露3 反思 nudge / L6 压缩召回 harness / L4 门控 / L2 审批作用域。"""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class TestReflectNudge:
    """露3 N 轮反思钩子：每 sediment_every_n 轮注入沉淀提示；已沉淀/未到期/关闭均不触发。"""

    def _mk(self, tmp_path, monkeypatch, interval=None):
        import luna_agent.teaching.agent as agent_mod

        monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))
        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        config_path = None
        if interval is not None:
            config_path = str(tmp_path / "config.yaml")
            (tmp_path / "config.yaml").write_text(
                f"reflect:\n  sediment_every_n: {interval}\n", encoding="utf-8")
        return TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=config_path,
            fresh=True,
        )

    @staticmethod
    def _nudges(agent):
        return [m for m in agent.messages
                if m.get("role") == "system" and "沉淀反思" in str(m.get("content", ""))]

    def test_no_nudge_before_interval(self, tmp_path, monkeypatch):
        agent = self._mk(tmp_path, monkeypatch, interval=5)
        for _ in range(4):
            agent._on_turn_end()
        assert self._nudges(agent) == [], "未到 N 轮不应注入 nudge"

    def test_nudge_at_interval_and_reset(self, tmp_path, monkeypatch):
        agent = self._mk(tmp_path, monkeypatch, interval=5)
        for _ in range(5):
            agent._on_turn_end()
        assert len(self._nudges(agent)) == 1, "第 N 轮应注入一次 nudge"
        for _ in range(4):
            agent._on_turn_end()
        assert len(self._nudges(agent)) == 1, "计数应已重置，未到下一个 N 轮不再提示"
        agent._on_turn_end()
        assert len(self._nudges(agent)) == 2, "下一个 N 轮再提示"

    def test_disabled_when_zero(self, tmp_path, monkeypatch):
        agent = self._mk(tmp_path, monkeypatch, interval=0)
        for _ in range(10):
            agent._on_turn_end()
        assert self._nudges(agent) == [], "0=关闭，永不提示"

    def test_skip_when_already_sedimented(self, tmp_path, monkeypatch):
        agent = self._mk(tmp_path, monkeypatch, interval=3)
        # 第 3 轮到期但该轮已调用 memory_save → 免提示且计数清零
        agent.messages.append({
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "memory_save", "arguments": "{}"}},
            ],
        })
        for _ in range(3):
            agent._on_turn_end()
        assert self._nudges(agent) == [], "已沉淀过不应重复提示"
        # 下一轮起重新计数，再走 3 轮（无沉淀）→ 提示
        agent.messages = []
        for _ in range(3):
            agent._on_turn_end()
        assert len(self._nudges(agent)) == 1

    def test_teaching_skill_save_also_exempts(self, tmp_path, monkeypatch):
        agent = self._mk(tmp_path, monkeypatch, interval=2)
        agent.messages.append({
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "teaching_skill_save", "arguments": "{}"}},
            ],
        })
        for _ in range(2):
            agent._on_turn_end()
        assert self._nudges(agent) == []

    def test_reset_context_clears_counter(self, tmp_path, monkeypatch):
        agent = self._mk(tmp_path, monkeypatch, interval=2)
        agent._on_turn_end()
        agent._reset_context_state()
        for _ in range(2):
            agent._on_turn_end()
        assert len(self._nudges(agent)) == 1, "重置后从 0 计数"

    def test_nudge_text_mentions_do_not_capture(self, tmp_path, monkeypatch):
        agent = self._mk(tmp_path, monkeypatch, interval=1)
        agent._on_turn_end()
        text = str(self._nudges(agent)[0]["content"])
        assert "memory_save" in text and "teaching_skill_save" in text
        assert "瞬态错误" in text, "nudge 应联动露1 反模式清单，防止沉淀污染"

    def test_render_turn_skips_nudge(self, tmp_path, monkeypatch):
        """绘图/创作类 turn（用过 render）免反思 nudge——迭代不打断。"""
        agent = self._mk(tmp_path, monkeypatch, interval=3)
        agent.messages.append({
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "render", "arguments": "{}"}},
            ],
        })
        for _ in range(3):
            agent._on_turn_end()
        assert self._nudges(agent) == [], "render turn 后不应注入反思 nudge"
        agent.messages = []
        for _ in range(3):
            agent._on_turn_end()
        assert len(self._nudges(agent)) == 1, "非绘图 turn 到期仍提示"


class TestToolAvailabilityGate:
    """L4 check_fn 门控：依赖缺失的工具从 schema 隐藏；TTL/last-good 缓存语义。"""

    @pytest.fixture(autouse=True)
    def _clear_avail_cache(self):
        from luna_agent.engine.tools import _tool_avail_cache

        _tool_avail_cache.clear()
        yield
        _tool_avail_cache.clear()

    def test_tool_available_without_dep_is_false(self, tmp_path):
        from luna_agent.engine.tools import make_engine_tools

        tools = {t.name: t for t in make_engine_tools(str(tmp_path))}
        assert tools["memory_save"].is_available() is False, "无 memory_store 应不可用"
        assert tools["todo_write"].is_available() is False, "无 todo_list 应不可用"
        assert tools["read"].is_available() is True, "无依赖工具恒可用"

    def test_tool_available_with_dep_is_true(self, tmp_path):
        from luna_agent.engine.tools import TodoList, make_engine_tools
        from luna_agent.teaching.memory import MemoryStore

        mem = MemoryStore(str(tmp_path), namespace="luna", user_id="u1")
        tools = {t.name: t for t in make_engine_tools(
            str(tmp_path), memory_store=mem, todo_list=TodoList())}
        assert tools["memory_save"].is_available() is True
        assert tools["todo_write"].is_available() is True

    def test_agent_schema_hides_gated_tools(self, tmp_path, monkeypatch):
        import luna_agent.teaching.agent as agent_mod

        monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))
        from luna_agent.teaching.agent import TeachingAgent

        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
        config_path = str(tmp_path / "config.yaml")
        (tmp_path / "config.yaml").write_text("memory:\n  enabled: false\n", encoding="utf-8")
        agent = TeachingAgent(
            project_root=str(tmp_path / "proj"),
            config_path=config_path,
            fresh=True,
            phase="execute",
        )
        names = {t.name for t in agent.tools}
        assert "memory_save" not in names, "记忆禁用时 memory_save 应隐藏"
        assert "teaching_skill_save" in names, "技能卡存储启用时应可见"

    def test_teaching_skill_save_hidden_without_store(self, tmp_path):
        from luna_agent.engine.tools import _tool_avail_cache
        from luna_agent.teaching.tools import make_tools

        tools = {t.name: t for t in make_tools(str(tmp_path))}
        assert tools["teaching_skill_save"].is_available() is False
        # 门控判定经进程级 TTL 缓存（对齐 hermes 进程缓存语义）——切换装配状态前清缓存
        _tool_avail_cache.clear()
        with_skill = {t.name: t for t in make_tools(
            str(tmp_path), skill_store=object())}
        assert with_skill["teaching_skill_save"].is_available() is True


class TestAvailabilityCache:
    """AvailabilityCache：TTL 内缓存结果；last-good 宽限覆盖瞬态探测失败。"""

    def test_ttl_caches_result(self):
        from luna_agent.engine.tools import AvailabilityCache

        cache = AvailabilityCache(ttl=60.0, grace=60.0)
        calls = {"n": 0}

        def probe():
            calls["n"] += 1
            return True

        assert cache.get("k", probe) is True
        assert cache.get("k", probe) is True
        assert calls["n"] == 1, "TTL 内应复用缓存，不再探测"

    def test_ttl_expiry_reprobes(self):
        import time as _time

        from luna_agent.engine.tools import AvailabilityCache

        cache = AvailabilityCache(ttl=0.05, grace=0.0)
        assert cache.get("k", lambda: True) is True
        _time.sleep(0.15)  # 3× TTL 余量：sleep 0.06 与阈值 0.05 贴边曾抖动
        assert cache.get("k", lambda: False) is False, "TTL 过期后按新探测结果为准"

    def test_last_good_grace_covers_transient_failure(self):
        import time as _time

        from luna_agent.engine.tools import AvailabilityCache

        cache = AvailabilityCache(ttl=0.05, grace=60.0)
        assert cache.get("k", lambda: True) is True
        _time.sleep(0.15)  # 3× TTL 余量（sleep 与阈值贴边曾抖动）
        assert cache.get("k", lambda: False) is True, "宽限期内瞬态失败仍按可用"

    def test_no_last_good_fails_fast(self):
        from luna_agent.engine.tools import AvailabilityCache

        cache = AvailabilityCache(ttl=0.0, grace=0.0)
        assert cache.get("k", lambda: False) is False


class TestApprovalScope:
    """L2 审批作用域三档（once/session/always）：判定顺序 + 白名单持久化。"""

    CMD = "python -c \"print(1)\""  # 非白名单（ask 类）、shell=False 可执行、无副作用

    def _tools(self, tmp_path, confirm=None, ttl=0.0, whitelist_path=None):
        from luna_agent.engine.tools import make_engine_tools

        calls = []
        cb = confirm or (lambda name, args: calls.append(name) or True)
        tools = {t.name: t for t in make_engine_tools(
            str(tmp_path / "proj"),
            approve_commands=True,
            confirm=cb,
            approve_token_ttl=ttl,
            approve_whitelist_path=whitelist_path,
        )}
        return tools, cb, calls

    def test_once_scope_reasks(self, tmp_path):
        calls = []

        def confirm(name, args):
            calls.append(1)
            return True  # 旧回调语义：本次（TTL=0 时仅本次）

        tools, _, _ = self._tools(tmp_path, confirm=confirm, ttl=0.0)
        tools["run"].handler({"command": self.CMD})
        tools["run"].handler({"command": self.CMD})
        assert len(calls) == 2, "once：每次都要确认"

    def test_ttl_keeps_old_semantics(self, tmp_path):
        calls = []

        def confirm(name, args):
            calls.append(1)
            return True

        tools, _, _ = self._tools(tmp_path, confirm=confirm, ttl=60.0)
        tools["run"].handler({"command": self.CMD})
        tools["run"].handler({"command": self.CMD})
        assert len(calls) == 1, "TTL 令牌：批准后 60s 内同类免确认（旧行为保留）"

    def test_session_scope_in_process(self, tmp_path):
        calls = []

        def confirm(name, args):
            calls.append(1)
            return "session"

        tools, _, _ = self._tools(tmp_path, confirm=confirm)
        tools["run"].handler({"command": self.CMD})
        tools["run"].handler({"command": self.CMD})
        assert len(calls) == 1, "session：本进程内免确认"
        assert not (tmp_path / "proj" / "approved_families.yaml").exists(), "session 不落盘"

    def test_always_scope_persists_across_instances(self, tmp_path):
        whitelist = str(tmp_path / "proj" / "approved_families.yaml")
        calls = []

        def confirm(name, args):
            calls.append(1)
            return "always"

        tools, _, _ = self._tools(tmp_path, confirm=confirm, whitelist_path=whitelist)
        tools["run"].handler({"command": self.CMD})
        assert len(calls) == 1
        # 新实例（模拟新进程）：白名单文件加载后静默放行
        tools2, _, calls2 = self._tools(tmp_path, confirm=lambda *_: calls2.append(1) or True,
                                        whitelist_path=whitelist)
        out = tools2["run"].handler({"command": self.CMD})
        assert calls2 == [], "always：白名单内命令不再询问"
        assert "1" in out

    def test_reject(self, tmp_path):
        tools, _, _ = self._tools(tmp_path, confirm=lambda name, args: False)
        out = tools["run"].handler({"command": self.CMD})
        assert "用户拒绝了命令审批" in out

    def test_deny_never_asks(self, tmp_path):
        calls = []
        tools, _, _ = self._tools(tmp_path, confirm=lambda *_: calls.append(1) or True)
        out = tools["run"].handler({"command": "taskkill /F /IM test.exe"})
        assert "不可审批放行" in out and calls == [], "危险命令直接拦截，不弹审批"

    def test_whitelist_file_in_protected_area(self, tmp_path):
        """白名单文件落在 data/ 受保护区：agent edit/write 工具改不了（对齐 hermes 审批写入）。"""
        from luna_agent.engine.tools import make_engine_tools

        proj = tmp_path / "proj"
        wl = proj / "data" / "approved_families.yaml"
        wl.parent.mkdir(parents=True, exist_ok=True)
        wl.write_text("permissions:\n  approved_families: []\n", encoding="utf-8")
        tools = {t.name: t for t in make_engine_tools(str(proj))}
        out = tools["edit"].handler({
            "path": "data/approved_families.yaml",
            "old_string": "x", "new_string": "y",
        })
        assert "受保护区域" in out
        out2 = tools["write"].handler({"path": "data/approved_families.yaml", "content": "x"})
        assert "受保护区域" in out2


class TestRenderCodeLimit:
    """v2.27 render 上限：工具描述告知限制 / max_code_chars 参数化 / 超限文案引导。"""

    def test_tool_desc_mentions_limit(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        tools = {t.name: t for t in make_tools(str(tmp_path))}
        assert "4000" in tools["render"].description and "超限" in tools["render"].description
        assert "loop_back()" in tools["render"].description, "回环原语提示"

    def test_tool_desc_limit_follows_config(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        tools = {t.name: t for t in make_tools(str(tmp_path), render_max_code_chars=8000)}
        assert "8000" in tools["render"].description, "描述上限应动态跟随配置"

    def test_over_limit_message_guides(self, tmp_path):
        from luna_agent.teaching.render import render_handler

        out = render_handler(
            {"code": "x" * 4001},
            generated_dir=str(tmp_path / "g"), project_root=str(tmp_path),
        )
        assert "代码过长" in out and "精简" in out

    def test_max_code_chars_param(self, tmp_path, monkeypatch):
        from luna_agent.teaching import render as render_mod

        monkeypatch.setattr(render_mod, "_run_plot_code", lambda *a, **k: (True, ""))
        out = render_mod.render_handler(
            {"code": "x" * 5000},
            generated_dir=str(tmp_path / "g"), project_root=str(tmp_path),
            max_code_chars=8000,
        )
        assert "代码过长" not in out, "上限放开后 5000 字符不应被拒"

    def test_make_tools_passthrough(self, tmp_path, monkeypatch):
        from luna_agent.teaching import render as render_mod
        from luna_agent.teaching.tools import make_tools

        monkeypatch.setattr(render_mod, "_run_plot_code", lambda *a, **k: (True, ""))
        tools = {t.name: t for t in make_tools(str(tmp_path), render_max_code_chars=8000)}
        out = tools["render"].handler({"code": "x" * 5000})
        assert "代码过长" not in out, "make_tools 应透传 render_max_code_chars"


class TestRenderDrawingGuidance:
    """v2.28 绘图指引：四条硬规矩必须留在工具描述里（成图质量无法自动判定，
    真正判据是人眼看 .workbuddy/gallery/ 的对比图；此处只锁「描述不许悄悄丢指引」）。"""

    def test_desc_warns_about_arrow_api(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        d = {t.name: t for t in make_tools(str(tmp_path))}["render"].description
        assert "FancyArrowPatch" in d, "箭头画法未提示（Line2D 不吃 arrowstyle）"
        assert "arrowstyle" in d

    def test_desc_warns_about_white_on_white(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        d = {t.name: t for t in make_tools(str(tmp_path))}["render"].description
        assert "白底" in d and "白色" in d, "白底画白线会看不见——真实事故"

    def test_desc_warns_against_class_definitions(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        d = {t.name: t for t in make_tools(str(tmp_path))}["render"].description
        assert "class" in d, "未提示别写 class/子类（会撞 dunder 白名单）"

    def test_desc_keeps_layout_hint(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        d = {t.name: t for t in make_tools(str(tmp_path))}["render"].description
        assert "layer_stack" in d, "分层图应指向 layer_stack 原语（v2.30）"

    def test_desc_points_at_layer_stack_for_layered_diagrams(self, tmp_path):
        """分层/架构图必须指向原语：手算排版必然压字（2026-09-14 实测 5/5 层全撞）。"""
        from luna_agent.teaching.tools import make_tools

        d = {t.name: t for t in make_tools(str(tmp_path))}["render"].description
        assert "layer_stack()" in d, "未把分层图指向原语"
        assert "分层" in d and "架构图" in d, "没说清什么时候该用它"


class TestLoopBackPrimitive:
    """v2.27 回环原语：一条连续实线沿图外缘绕行，出口/入口在框侧边中点，不压框。"""

    def _ax(self):
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(13, 10))
        ax.set_xlim(0, 13)
        ax.set_ylim(0, 10)
        ax.axis("off")
        return fig, ax

    def test_right_loop_geometry(self):
        from luna_agent.teaching.render import loop_back

        fig, ax = self._ax()
        loop_back(ax, (3, 8, 4, 1), (3, 2, 4, 1), side="right", label="继续下一轮")
        # 通道 x = 最外沿(7) + pad 0.55
        channel = 7.55
        lines = ax.lines
        assert len(lines) == 2
        # ① 出口水平段：起于 from 右边中点 (7, 8.5)，止于通道
        assert lines[0].get_xdata().tolist() == [7, channel]
        assert lines[0].get_ydata().tolist() == [8.5, 8.5]
        # ② 通道垂直段：连续（第一段终点 == 第二段起点）
        assert lines[0].get_xdata().tolist()[-1] == lines[1].get_xdata().tolist()[0]
        assert lines[1].get_xdata().tolist() == [channel, channel]
        # ③ 末段箭头：通道 → to 右边中点 (7, 2.5)
        from matplotlib.patches import FancyArrowPatch

        arrows = [p for p in ax.patches if isinstance(p, FancyArrowPatch)]
        assert len(arrows) == 1
        a = arrows[0]
        pA, pB = a._posA_posB  # posA=通道→to 边中点，(起点, 终点)
        assert tuple(pA) == (channel, 2.5) and tuple(pB) == (7, 2.5)

    def test_left_loop_channel(self):
        from luna_agent.teaching.render import loop_back

        fig, ax = self._ax()
        loop_back(ax, (4, 8, 4, 1), (4, 2, 4, 1), side="left", label="回退")
        channel = 4 - 0.55
        x = ax.lines[1].get_xdata().tolist()
        assert x[0] == channel and all(abs(v - channel) < 1e-9 for v in x), "左侧通道在框体之外"

    def test_wrapper_injects_helper(self):
        from luna_agent.teaching.render import (
            _LAYER_HELPER_SRC,
            _LOOP_HELPER_SRC,
            _WRAPPER_TEMPLATE,
        )

        wrapped = _WRAPPER_TEMPLATE.format(
            img_preamble="", code="", out_path="x.png",
            loop_helper=_LOOP_HELPER_SRC, layer_helper=_LAYER_HELPER_SRC)
        assert "def loop_back" in wrapped, "模板应注入 loop_back 原语源码"
        assert "def layer_stack" in wrapped, "模板应注入 layer_stack 原语源码（v2.30）"

    def test_tool_desc_mentions_helper(self, tmp_path):
        from luna_agent.teaching.tools import make_tools

        tools = {t.name: t for t in make_tools(str(tmp_path))}
        assert "loop_back()" in tools["render"].description


class TestWriteExtGuard:
    """v2.27 审核 ②：write 工具禁止创建无扩展名文件（.env/Dockerfile 类）。"""

    def test_extensionless_write_rejected(self, tmp_path):
        from luna_agent.engine.tools import make_engine_tools

        tools = {t.name: t for t in make_engine_tools(str(tmp_path))}
        for name in (".env", "Dockerfile", "Makefile"):
            out = tools["write"].handler({"path": name, "content": "x"})
            assert "禁止创建此类型文件" in out, name

    def test_normal_ext_unaffected(self, tmp_path):
        from luna_agent.engine.tools import make_engine_tools

        tools = {t.name: t for t in make_engine_tools(str(tmp_path))}
        out = tools["write"].handler({"path": "a.py", "content": "x"})
        assert "已创建文件" in out


class TestCompressionRecallHarness:
    """L6 压缩召回评测 harness（hermes evals/compaction 教学版简化）：金标事实抽取/判分。"""

    def test_extract_golden_facts(self):
        from scripts.compression_recall_eval import extract_golden_facts, make_fixture

        transcript = make_fixture(n_turns=12)
        facts = extract_golden_facts(transcript)
        assert len(facts) >= 3
        regions = {f["region"] for f in facts}
        assert "head" in regions and "middle" in regions and "tail" in regions

    def test_score_recall(self):
        from scripts.compression_recall_eval import score_recall

        facts = [
            {"id": "f1", "question": "判别式是什么？", "answer": "b²-4ac"},
            {"id": "f2", "question": "根是多少？", "answer": "1 和 2"},
        ]
        answers = {"f1": "b²-4ac", "f2": "完全答错"}
        score = score_recall(facts, answers)
        assert score["exact"] == 1 and score["miss"] == 1
        assert score["total"] == 2 and 0 <= score["score"] <= 2

    def test_region_buckets(self):
        from scripts.compression_recall_eval import region_buckets

        counts = region_buckets({"head": 5, "middle": 3, "tail": 2})
        assert counts == {"head": 5, "middle": 3, "tail": 2}
