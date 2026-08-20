"""学情分析测试 — csv 解析/统计正确性/图表产物（教学事务工具箱 v2.18）。"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.grade_analysis import (  # noqa: E402
    build_report,
    compute_stats,
    conclude,
    parse_grade_table,
    render_grade_chart,
)

CSV = "姓名,班级,分数\n张三,一班,85\n李四,一班,72\n王五,二班,58\n赵六,二班,90\n"


class TestParseGradeTable:
    def test_header_detected(self):
        rows, score_col, class_col = parse_grade_table(CSV)
        assert score_col == "分数"
        assert class_col == "班级"
        assert len(rows) == 4

    def test_no_header_defaults_last_column(self):
        text = "85\n72\n"
        rows, score_col, class_col = parse_grade_table(text)
        assert score_col == "col0"
        assert class_col is None
        assert len(rows) == 2

    def test_mixed_row_without_header_picks_numeric_column(self):
        """「姓名,分数」无表头：数值占比最高的列被识别为分数列（行为正确，列名不苛求）。"""
        rows, score_col, _ = parse_grade_table("张三,85\n李四,72\n")
        vals = [r.get(score_col) for r in rows]
        assert [float(v) for v in vals] == [85.0, 72.0]

    def test_empty_table(self):
        rows, score_col, _ = parse_grade_table("")
        assert rows == [] and score_col == ""

    def test_duplicate_header_deduped(self):
        text = "分数,分数\n85,1\n72,2\n"
        rows, score_col, _ = parse_grade_table(text)
        assert score_col in ("分数", "分数.2")


class TestComputeStats:
    def test_stats_correct(self):
        rows, score_col, class_col = parse_grade_table(CSV)
        stats = compute_stats(rows, score_col, class_col)
        assert stats["n"] == 4
        assert stats["avg"] == 76.2
        assert stats["pass_rate"] == 75.0
        assert stats["max"] == 90.0 and stats["min"] == 58.0
        assert stats["buckets"] == {"0-59": 1, "60-69": 0, "70-79": 1, "80-89": 1, "90-100": 1}
        assert stats["classes"][0]["avg"] == 78.5  # 一班

    def test_no_valid_scores(self):
        stats = compute_stats([{"分数": "abc"}], "分数", None)
        assert stats["error"] and stats["n"] == 0


class TestChartConclusionReport:
    def test_chart_png_generated(self, tmp_path):
        rows, score_col, class_col = parse_grade_table(CSV)
        stats = compute_stats(rows, score_col, class_col)
        fname = render_grade_chart(stats, str(tmp_path))
        assert fname.endswith(".png")
        assert os.path.isfile(tmp_path / fname)
        assert os.path.getsize(tmp_path / fname) > 500

    def test_conclusion_has_numbers(self):
        rows, score_col, class_col = parse_grade_table(CSV)
        stats = compute_stats(rows, score_col, class_col)
        text = conclude(stats)
        assert "76.2" in text and "75.0" in text

    def test_report_structure(self):
        rows, score_col, class_col = parse_grade_table(CSV)
        stats = compute_stats(rows, score_col, class_col)
        report = build_report(stats, "/data/generated/x.png", "结论", "demo.csv")
        assert "# 学情分析报告" in report
        assert "| 平均分 | 76.2 |" in report
        assert "![分数段分布](/data/generated/x.png)" in report
        assert "## 班级对比" in report
