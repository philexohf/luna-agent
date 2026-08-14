"""搜索工具净化测试 — grep/read 不扫描二进制与运行时数据文件（评审 P0 修复）。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.core.tools import make_tools  # noqa: E402


@pytest.fixture()
def tools(tmp_path):
    return {t.name: t for t in make_tools(str(tmp_path))}


class TestGrepSkipsRuntimeData:
    def test_skips_db_jsonl_log(self, tmp_path, tools):
        """runtime 数据文件即使含匹配串也不进结果（曾扫出 meter.db 乱码与 L1 追踪）。"""
        (tmp_path / "match.txt").write_text("needle 在源码里\n", encoding="utf-8")
        (tmp_path / "meter.db").write_bytes(b"needle\x00binary")
        (tmp_path / "trace.jsonl").write_text('{"summary": "needle"}\n', encoding="utf-8")
        (tmp_path / "app.log").write_text("needle in log\n", encoding="utf-8")
        out = tools["grep"].handler({"pattern": "needle"})
        assert "match.txt" in out
        assert "meter.db" not in out
        assert "trace.jsonl" not in out
        assert "app.log" not in out

    def test_skips_unknown_binary_by_sniff(self, tmp_path, tools):
        """未知扩展名的二进制文件：null 字节嗅探跳过（不按扩展名硬编码兜不住的类型）。"""
        (tmp_path / "blob.bin").write_bytes(b"\x00\x01needle\x02")
        (tmp_path / "code.py").write_text("# needle\n", encoding="utf-8")
        out = tools["grep"].handler({"pattern": "needle"})
        assert "code.py" in out
        assert "blob.bin" not in out


class TestReadRejectsBinary:
    def test_binary_file_refused(self, tmp_path, tools):
        (tmp_path / "blob.bin").write_bytes(b"\x00\x01\x02")
        out = tools["read"].handler({"path": "blob.bin"})
        assert "二进制文件" in out

    def test_text_file_still_readable(self, tmp_path, tools):
        (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
        out = tools["read"].handler({"path": "a.txt"})
        assert "hello" in out
