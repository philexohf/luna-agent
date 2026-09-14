"""max-tokens sticky 测试（v2.26）：finish_reason=length 不再被当正常完成返回。

对齐 DSH：触顶后「这轮没写完」钉死——注入纠正让模型补完；连续截断至轮数耗尽兜底。
"""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.teaching.agent as agent_mod  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_agent_root(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))


def _mk_agent(tmp_path, monkeypatch):
    from luna_agent.teaching.agent import TeachingAgent

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    return TeachingAgent(
        project_root=str(tmp_path / "proj"),
        config_path=str(tmp_path / "nonexistent.yaml"),
        fresh=True,
    )


def _delta(content="", finish_reason="", tool_calls=None):
    return SimpleNamespace(content=content, finish_reason=finish_reason,
                           tool_calls=tool_calls, reasoning_content=None)


def _chunk(delta):
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)])


def _chunk_with_finish(delta, finish_reason):
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason)])


def _sequence(*items):
    """构造流：每个元素为 str（普通 chunk）或 (content, finish_reason) 二元组。"""

    def gen():
        for item in items:
            if isinstance(item, tuple):
                body, fr = item
                yield _chunk_with_finish(_delta(body, fr), fr)
            else:
                yield _chunk(_delta(item))
    return gen()


class TestMaxTokensSticky:
    def test_length_triggers_correction_then_resume(self, tmp_path, monkeypatch):
        """第一轮触顶 → 注入纠正 → 第二轮补完（stop）→ 返回完整文本。"""
        agent = _mk_agent(tmp_path, monkeypatch)
        calls = []

        def fake_stream(messages, tools=None):
            calls.append(messages)
            n = len(calls)
            if n == 1:
                return _sequence(("上半段回答", "length"))
            return _sequence(("下半段回答", "stop"))

        llm = Mock()
        llm.chat_stream = Mock(side_effect=fake_stream)
        llm.last_usage = None
        agent.llm = llm
        streamed: list[str] = []
        result = agent.chat("讲一讲量子计算", on_stream=lambda t: streamed.append(t))
        # 两轮调用；第二轮的纠正提示已注入历史
        assert len(calls) == 2
        corrections = [m for m in agent.messages
                       if m["role"] == "system" and "长度限制被截断" in str(m.get("content", ""))]
        assert corrections, "未注入截断纠正"
        # 流式输出 = 两段拼接（半截 + 续写）；返回值 = 最后一轮文本
        assert "".join(streamed) == "上半段回答下半段回答"
        assert result == "下半段回答"

    def test_normal_stop_single_call(self, tmp_path, monkeypatch):
        """正常一轮 stop：无纠正、单次调用（回归——新逻辑零影响）。"""
        agent = _mk_agent(tmp_path, monkeypatch)
        calls = []

        def fake_stream(messages, tools=None):
            calls.append(messages)
            return _sequence(("完整回答", "stop"))

        llm = Mock()
        llm.chat_stream = Mock(side_effect=fake_stream)
        llm.last_usage = None
        agent.llm = llm
        result = agent.chat("你好")
        assert len(calls) == 1
        assert result == "完整回答"
        assert not any("被截断" in str(m.get("content", "")) for m in agent.messages)

    def test_repeated_length_reaches_max_turns(self, tmp_path, monkeypatch):
        """每轮都截断 → 轮数耗尽兜底返回带提示的文本。"""
        agent = _mk_agent(tmp_path, monkeypatch)
        agent.max_turns = 3  # 压小轮数便于测试

        def fake_stream(messages, tools=None):
            return _sequence(("又一段", "length"))

        llm = Mock()
        llm.chat_stream = Mock(side_effect=fake_stream)
        llm.last_usage = None
        agent.llm = llm
        result = agent.chat("长回答")
        assert "不完整" in result
        assert agent.llm.chat_stream.call_count == agent.max_turns

    def test_sticky_not_reset_by_empty_step(self, tmp_path, monkeypatch):
        """触顶后模型空转（无文本 stop）→ 不把半截当完成返回，继续纠正直到真正补完。"""
        agent = _mk_agent(tmp_path, monkeypatch)
        calls = []

        def fake_stream(messages, tools=None):
            calls.append(messages)
            n = len(calls)
            if n == 1:
                return _sequence(("半截分析", "length"))
            if n == 2:
                return _sequence(("", "stop"))  # 空转：无产出
            return _sequence(("补完内容", "stop"))

        llm = Mock()
        llm.chat_stream = Mock(side_effect=fake_stream)
        llm.last_usage = None
        agent.llm = llm
        streamed: list[str] = []
        result = agent.chat("多步任务", on_stream=lambda t: streamed.append(t))
        assert len(calls) == 3, "空转步应触发纠正继续，而非返回半截"
        assert "".join(streamed) == "半截分析补完内容"
        assert result == "补完内容"


class TestTruncatedToolArgs:
    """被截断的工具参数不得被报成「缺少参数」（v2.29）。

    真实事故：2026-09-14 08:09 用户让露娜「绘制一下本项目的系统架构图」，第一次 render
    的参数在 1941 字符处被 max_tokens 截断（日志 08:09:00 finish_reason=length），
    参数尾部停在 `ax.add_patch(F`。引擎把 JSONDecodeError 静默退化成空 dict，
    下游 validate({}) 于是报「参数错误: 缺少 code」——模型以为自己漏传参数、整段重写。
    """

    # 截断样本：取自真实会话 sessions/luna/default/autosave.json 消息[8] 的开头。
    # 该文件是滚动自动保存、已被后续会话覆盖，故样本内联固化在此（别去仓库里找消息[8]）。
    TRUNCATED = '{"code": "import matplotlib\\nmatplotlib.use(\\"Agg\\")\\nax.add_patch(F'

    def _agent_with_spy(self, tmp_path, monkeypatch):
        """装一个带必填参数的探针工具，记录 handler 是否被调用。

        注意：不能只往 _all_tools 里 append——导师人设的 manifest 工具白名单
        （teaching/agent.py::tools 属性）会按名字过滤，探针会被挡在暴露集之外，
        _execute_tool 直接拒绝执行，用例就测不到解析分支了。这里显式覆写装配。
        """
        from luna_agent.engine.tools import Tool

        agent = _mk_agent(tmp_path, monkeypatch)
        called: list[dict] = []
        spy = Tool(
            name="probe",
            description="探针（测试用）",
            parameters={"must": {"type": "string"}},
            handler=lambda args: (called.append(args), "探针已执行")[1],
            readonly=True,
        )
        agent._all_tools = [spy]
        agent.tool_map = {"probe": spy}
        monkeypatch.setattr(agent_mod.TeachingAgent, "tools",
                            property(lambda self: list(self._all_tools)))
        agent.enable_tools(True)
        return agent, called

    def test_truncated_args_not_reported_as_missing_param(self, tmp_path, monkeypatch):
        agent, called = self._agent_with_spy(tmp_path, monkeypatch)
        results, _, _ = agent._append_tool_results(
            {0: {"id": "c1", "name": "probe", "arguments": self.TRUNCATED}})
        out = results[0][1]
        assert "缺少" not in out, f"截断被误报成漏传参数：{out}"
        assert "不是完整 JSON" in out, f"未点明参数不完整：{out}"
        assert "截断" in out, f"未点明真因（截断）：{out}"
        assert "压短" in out or "精简" in out or "拆" in out, f"未给出可执行的修法：{out}"
        assert not called, "参数半截却仍然执行了 handler"

    def test_truncated_args_keep_failed_status(self, tmp_path, monkeypatch):
        """终态判定与审计口径不变（FAILED_MARKERS 前缀仍是「参数错误: 」）。"""
        from luna_agent.engine.tools import is_failed_result

        agent, _ = self._agent_with_spy(tmp_path, monkeypatch)
        results, _, statuses = agent._append_tool_results(
            {0: {"id": "c1", "name": "probe", "arguments": self.TRUNCATED}})
        assert statuses[0][1] == "failed"
        assert is_failed_result(results[0][1]), "前缀变了会让审计把失败记成 success"

    def test_truncated_args_result_recorded_in_history(self, tmp_path, monkeypatch):
        """必须回填 tool 消息——否则 tool_call 没有对应结果，违反消息协议。"""
        agent, _ = self._agent_with_spy(tmp_path, monkeypatch)
        agent._append_tool_results({0: {"id": "c1", "name": "probe", "arguments": self.TRUNCATED}})
        tool_msgs = [m for m in agent.messages if m.get("role") == "tool"]
        assert tool_msgs and tool_msgs[-1]["tool_call_id"] == "c1"

    def test_valid_args_still_execute(self, tmp_path, monkeypatch):
        """回归：正常参数照常执行。"""
        agent, called = self._agent_with_spy(tmp_path, monkeypatch)
        _, _, statuses = agent._append_tool_results(
            {0: {"id": "c1", "name": "probe", "arguments": '{"must": "x"}'}})
        assert called == [{"must": "x"}]
        assert statuses[0][1] == "success"

    def test_empty_args_still_execute(self, tmp_path, monkeypatch):
        """回归：无参调用（arguments 为空串）不是「解析失败」，必须照常走校验。"""
        agent, called = self._agent_with_spy(tmp_path, monkeypatch)
        results, _, _ = agent._append_tool_results(
            {0: {"id": "c1", "name": "probe", "arguments": ""}})
        assert "缺少必填参数" in results[0][1], "空参数应走正常校验路径（报缺必填）"
        assert "不是完整 JSON" not in results[0][1], "空参数被误判成截断"
        assert called == [], "参数校验未通过不该进 handler"

    def test_valid_json_non_object_keeps_old_behavior(self, tmp_path, monkeypatch):
        """回归：合法 JSON 但不是 object（数组）→ 仍按空 dict 走校验，行为不变。"""
        agent, called = self._agent_with_spy(tmp_path, monkeypatch)
        results, _, _ = agent._append_tool_results(
            {0: {"id": "c1", "name": "probe", "arguments": "[1, 2]"}})
        assert "缺少必填参数" in results[0][1], "非 object 仍按旧行为退化成空 dict 走校验"
        assert "不是完整 JSON" not in results[0][1], "合法 JSON 被误判成截断"
        assert called == []

    def test_dict_arguments_still_accepted(self, tmp_path, monkeypatch):
        """回归：内部调用方直传 dict（已解析）不受影响。"""
        agent, called = self._agent_with_spy(tmp_path, monkeypatch)
        _, _, statuses = agent._append_tool_results(
            {0: {"id": "c1", "name": "probe", "arguments": {"must": "y"}}})
        assert called == [{"must": "y"}]
        assert statuses[0][1] == "success"
