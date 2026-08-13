"""流量计量测试 — Meter 落库 / 按日聚合 / 开关 / 容错。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.core.db import open_db
from luna_agent.core.meter import Meter, UsageRecord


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
