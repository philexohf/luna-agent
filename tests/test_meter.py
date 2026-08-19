"""流量计量测试 — Meter 落库 / 按日聚合 / 开关 / 容错。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.engine.db import open_db
from luna_agent.engine.meter import Meter, UsageRecord


def test_record_inserts_row(tmp_path):
    db = tmp_path / "meter.db"
    Meter(str(db)).record(UsageRecord("deepseek", "deepseek-v4-pro", "chat_stream", 10, 5, 15), user_id="u1")
    with open_db(db) as conn:
        row = conn.execute(
            "SELECT user_id, provider, model, request_type, prompt_tokens,"
            " completion_tokens, total_tokens FROM llm_usage"
        ).fetchone()
    assert row == ("u1", "deepseek", "deepseek-v4-pro", "chat_stream", 10, 5, 15)


def test_summary_aggregates_by_day(tmp_path):
    db = tmp_path / "meter.db"
    meter = Meter(str(db))
    meter.record(UsageRecord("deepseek", "deepseek-v4-pro", "chat", 100, 50, 150))
    meter.record(UsageRecord("deepseek", "deepseek-v4-pro", "chat_stream", 200, 100, 300))
    summary = meter.summary(days=7)
    assert summary["total_requests"] == 2
    assert summary["total_tokens"] == 450
    assert len(summary["by_day"]) == 1
    assert summary["by_day"][0]["requests"] == 2
    assert summary["by_day"][0]["total_tokens"] == 450


def test_summary_filters_old_rows(tmp_path):
    db = tmp_path / "meter.db"
    meter = Meter(str(db))
    with open_db(db) as conn:
        conn.execute(
            "INSERT INTO llm_usage (ts, user_id, provider, model, request_type,"
            " prompt_tokens, completion_tokens, total_tokens)"
            " VALUES ('2020-01-01T00:00:00', 'default', 'deepseek', 'deepseek-v4-pro', 'chat', 1, 1, 2)"
        )
        conn.commit()
    assert meter.summary(days=7)["total_requests"] == 0


def test_disabled_meter_records_nothing(tmp_path):
    db = tmp_path / "meter.db"
    meter = Meter(str(db), enabled=False)
    meter.record(UsageRecord("deepseek", "deepseek-v4-pro", "chat", 1, 2, 3))
    assert meter.summary()["total_requests"] == 0


def test_record_failure_silently_skipped(tmp_path):
    """数据库不可用（路径是目录）时 record 静默跳过，不抛异常、不阻断主流程。"""
    bad_path = tmp_path / "meter.db"
    bad_path.mkdir()
    meter = Meter(str(bad_path))
    meter.record(UsageRecord("deepseek", "deepseek-v4-pro", "chat", 1, 2, 3))


def test_today_counts_natural_day_only(tmp_path):
    """BUG 修复：today() 按自然日（午夜起）聚合——昨天用量不计入今日（UI 不清零事故）。"""
    import time

    db = tmp_path / "meter.db"
    meter = Meter(str(db))
    yesterday = time.strftime("%Y-%m-%dT10:00:00", time.localtime(time.time() - 86400))
    with open_db(db) as conn:
        conn.execute(
            "INSERT INTO llm_usage (ts, user_id, provider, model, request_type,"
            " prompt_tokens, completion_tokens, total_tokens)"
            " VALUES (?, 'default', 'deepseek', 'deepseek-v4-pro', 'chat', 100, 100, 200)",
            (yesterday,),
        )
        conn.commit()
    meter.record(UsageRecord("deepseek", "deepseek-v4-pro", "chat_stream", 10, 5, 15))
    today = meter.today()
    assert today["total_tokens"] == 15  # 只算今天
    assert today["total_requests"] == 1
    assert today["day"] == time.strftime("%Y-%m-%d")


def test_today_empty_returns_zero(tmp_path):
    meter = Meter(str(tmp_path / "meter.db"))
    today = meter.today()
    assert today["total_tokens"] == 0
    assert today["total_requests"] == 0


def test_today_error_path_same_shape(tmp_path):
    """评审修复：数据库不可用时响应形状与成功路径一致（键集齐全，不 KeyError）。"""
    bad_path = tmp_path / "meter.db"
    bad_path.mkdir()  # 路径是目录 → 打开失败 → 异常分支
    today = Meter(str(bad_path)).today()
    assert set(today.keys()) == {"day", "total_requests", "prompt_tokens", "completion_tokens", "total_tokens"}
    assert today["total_tokens"] == 0
