"""三层记忆测试 — teaching/memory_layers.py（L1 TraceWriter + L3 LearnerProfile）。"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luna_agent.teaching.memory_layers import LearnerProfile, TraceEvent, TraceWriter  # noqa: E402


@pytest.fixture()
def base(tmp_path):
    return str(tmp_path / "memory")


class TestTraceWriter:
    def test_append_writes_jsonl(self, base):
        w = TraceWriter(base)
        w.append(TraceEvent(ts="2026-08-12T10:00:00", event_type="user_msg", surface="chat",
                            summary="你好", detail={"length": 2}))
        # ADR #19：base_dir 即最终存储目录（不再自行追加 learner/）
        path = os.path.join(base, "traces", "chat", "2026-08-12.jsonl")
        assert os.path.isfile(path)
        events = w.read_surface("chat", "2026-08-12")
        assert len(events) == 1
        assert events[0]["event_type"] == "user_msg"
        assert events[0]["summary"] == "你好"

    def test_append_multiple_surfaces(self, base):
        w = TraceWriter(base)
        for i in range(3):
            w.append(TraceEvent(ts=f"2026-08-12T10:0{i}:00", event_type="tool_call", surface="code",
                                summary=f"事件{i}", detail={}))
        assert w.event_count("code", "2026-08-12") == 3
        assert w.event_count(date="2026-08-12") == 3

    def test_recent_events_sorted_and_limited(self, base):
        w = TraceWriter(base)
        for i in range(10):
            w.append(TraceEvent(ts=f"2026-08-12T10:00:{i:02d}", event_type="user_msg", surface="chat",
                                summary=f"e{i}", detail={}))
        recent = w.recent_events(["chat"], n=3, date="2026-08-12")
        assert len(recent) == 3
        assert recent[-1]["summary"] == "e9"  # 按 ts 排序取最后

    def test_empty_surface_returns_empty(self, base):
        w = TraceWriter(base)
        assert w.read_surface("quiz", "2026-08-12") == []

    def test_cleanup_old(self, base):
        """保留窗口内的文件不被清理——日期动态生成（硬编码日期会随时间漂移成时间炸弹，2026-08-19 修复）。"""
        from datetime import date, timedelta

        w = TraceWriter(base)
        old_dir = os.path.join(base, "traces", "chat")
        os.makedirs(old_dir, exist_ok=True)
        old = os.path.join(old_dir, "2020-01-01.jsonl")
        new = os.path.join(old_dir, f"{(date.today() - timedelta(days=2)).isoformat()}.jsonl")
        open(old, "w").close()
        open(new, "w").close()
        deleted = w.cleanup_old(keep_days=7)
        assert deleted == 1
        assert not os.path.isfile(old)
        assert os.path.isfile(new)


class TestLearnerProfile:
    def test_empty_when_missing(self, base):
        p = LearnerProfile(base)
        assert p.read() == ""
        assert p.as_prompt_block() == ""

    def test_write_and_read(self, base):
        p = LearnerProfile(base)
        p.write("强项：Python 基础扎实；弱项：注意力机制")
        assert "强项" in p.read()

    def test_prompt_block_format(self, base):
        p = LearnerProfile(base)
        p.write("学生偏好苏格拉底式提问")
        block = p.as_prompt_block()
        assert "学习者画像" in block
        assert "学生偏好苏格拉底式提问" in block

    def test_needs_update_no_file(self, base):
        p = LearnerProfile(base)
        # 无画像文件也要求事件数达标：避免切换导师后每轮都触发 LLM 综合
        assert p.needs_update(0) is False
        assert p.needs_update(20) is True

    def test_needs_update_threshold(self, base):
        p = LearnerProfile(base)
        p.write("画像")
        assert p.needs_update(20, threshold=20) is True
        assert p.needs_update(5, threshold=20) is False
