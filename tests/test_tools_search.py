"""搜索工具净化测试 — grep/read 不扫描二进制与运行时数据文件（评审 P0 修复）。"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.tools import make_tools, set_tool_cancel  # noqa: E402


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


class TestGrepSkipNotice:
    """搜索盲区告知（2026-08-15）：性能盲区必须告知，防「把没搜到当不存在」的误判。"""

    def test_notice_when_data_dir_exists(self, tmp_path, tools):
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "dataset.txt").write_text("needle 在数据里\n", encoding="utf-8")
        out = tools["grep"].handler({"pattern": "needle"})
        assert "已跳过 data/" in out  # 盲区告知
        assert "dataset.txt" not in out  # 默认确实没搜

    def test_no_notice_without_data_dir(self, tmp_path, tools):
        out = tools["grep"].handler({"pattern": "nothing"})
        assert "已跳过 data/" not in out

    def test_path_param_searches_data(self, tmp_path, tools):
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "dataset.txt").write_text("needle 在数据里\n", encoding="utf-8")
        out = tools["grep"].handler({"pattern": "needle", "path": "data"})
        assert "dataset.txt" in out  # 指定子路径绕过跳过
        assert "已跳过 data/" not in out  # search_root=data 下无 data 子目录，不提示

    def test_runtime_ext_files_in_notice(self, tmp_path, tools):
        (tmp_path / "data").mkdir()
        out = tools["grep"].handler({"pattern": "x"})
        assert ".db" in out or ".jsonl" in out  # 提示包含运行时数据扩展名


class TestGrepSkipsVendorDirs:
    """v2.16：跳过 vendor 镜像树与运行时目录（docs 下 GB 级第三方源码——grep 卡死事故根因）。"""

    def test_skips_vendor_mirror(self, tmp_path, tools):
        (tmp_path / "docs" / "deepseek-harness-master").mkdir(parents=True)
        (tmp_path / "docs" / "deepseek-harness-master" / "a.py").write_text("needle in mirror\n", encoding="utf-8")
        (tmp_path / "docs" / "deepseek-harness-master" / "b.py").write_text("needle2\n", encoding="utf-8")
        (tmp_path / "code.py").write_text("needle in src\n", encoding="utf-8")
        out = tools["grep"].handler({"pattern": "needle"})
        assert "code.py" in out
        assert "deepseek-harness-master" not in out

    def test_skips_runtime_dirs(self, tmp_path, tools):
        for d in ("memory", "sessions", "snapshots", "logs", "rag_index", "dist", "imported_personas"):
            p = tmp_path / d
            p.mkdir(parents=True, exist_ok=True)
            (p / "x.txt").write_text("needle here\n", encoding="utf-8")
        (tmp_path / "keep.txt").write_text("needle kept\n", encoding="utf-8")
        out = tools["grep"].handler({"pattern": "needle"})
        assert "keep.txt" in out
        for d in ("memory", "sessions", "snapshots", "logs", "rag_index", "dist", "imported_personas"):
            assert f"{d}\\x" not in out and f"{d}/x" not in out

    def test_skips_all_docs_mirror_trees(self, tmp_path, tools):
        """2026-08-25 补全：docs/ 下其余调研镜像树（codex/crewAI/deepagents/hermes/langchain）
        必须 skip——曾致全项目 grep 超预算提前停止，engine/teaching/tests 后序目录搜不到。"""
        mirrors = ("codex-main", "crewAI-main", "deepagents-main", "hermes-agent-main", "langchain-master")
        for d in mirrors:
            p = tmp_path / "docs" / d
            p.mkdir(parents=True, exist_ok=True)
            (p / "x.py").write_text("needle in mirror\n", encoding="utf-8")
        (tmp_path / "zz_keep.py").write_text("needle in src\n", encoding="utf-8")
        out = tools["grep"].handler({"pattern": "needle"})
        assert "zz_keep.py" in out  # 字母序排在 docs 后的文件仍能命中
        for d in mirrors:
            assert d not in out

    def test_unregistered_mirror_tree_is_skipped_by_convention(self, tmp_path, tools):
        """2026-09-15 根治：docs/ 下的调研镜像树按**命名约定**跳过，不必逐棵登记。

        复发史：v2.16（deepseek-harness）→ 2026-08-25（codex/crewAI/deepagents/hermes/langchain，
        共 4.8 万文件）→ 2026-09-15（openclaw-main，4.28 万文件）。三次的症状完全相同：
        全项目 grep 扫描文件数超预算提前停止 → engine/teaching 字母序在后，永远搜不到。
        本用例造的是**从未登记过**的目录名——它必须靠约定被跳过，否则下次还会复发。
        """
        for d in ("brand-new-research-main", "another-tool-master", "acme-dev"):
            p = tmp_path / "docs" / d
            p.mkdir(parents=True, exist_ok=True)
            (p / "x.py").write_text("needle in mirror\n", encoding="utf-8")
        (tmp_path / "zz_keep.py").write_text("needle in src\n", encoding="utf-8")
        out = tools["grep"].handler({"pattern": "needle"})
        assert "zz_keep.py" in out
        for d in ("brand-new-research-main", "another-tool-master", "acme-dev"):
            assert d not in out, f"{d} 未被约定跳过（镜像树又漏登记了）"

    def test_docs_material_dirs_are_not_skipped(self, tmp_path, tools):
        """反向守卫：约定只认镜像树后缀，`docs/` 下的**资料**目录照常搜。

        防「一刀切跳 docs 子目录」的过修——K12题库 / 课标OCR 这些是要被搜到的真资料。
        """
        for d in ("K12题库", "课标OCR", "render示例"):
            p = tmp_path / "docs" / d
            p.mkdir(parents=True, exist_ok=True)
            (p / "x.txt").write_text("needle in material\n", encoding="utf-8")
        out = tools["grep"].handler({"pattern": "needle"})
        for d in ("K12题库", "课标OCR", "render示例"):
            assert d in out, f"{d} 被误跳（约定过宽）"

    def test_scan_budget_halts(self, tmp_path, tools):
        """扫描文件数超预算 → 停止并提示收窄（防大目录无限扫）。

        Phase B P3（2026-08-19）：实现已迁 engine/tools.py——monkeypatch 须打实现层
        （re-export 层修改不影响 handler 闭包读取的全局）。
        """
        import luna_agent.engine.tools as engine_tools_mod

        big = tmp_path / "big"
        big.mkdir()
        for i in range(30):
            (big / f"f{i}.txt").write_text("haystack\n", encoding="utf-8")
        engine_tools_mod.MAX_GREP_FILES = 10  # 临时压预算触发
        try:
            out = tools["grep"].handler({"pattern": "needle"})
        finally:
            engine_tools_mod.MAX_GREP_FILES = 20000
        assert "已停止" in out and "收窄范围" in out


class TestGrepPathAsFile:
    """2026-08-25：path 传文件路径时提示而非静默「无匹配」（模型常把文件当目录传）。"""

    def test_path_as_file_returns_hint(self, tmp_path, tools):
        (tmp_path / "a.py").write_text("needle\n", encoding="utf-8")
        out = tools["grep"].handler({"pattern": "needle", "path": "a.py"})
        assert "文件而非目录" in out and "read" in out


class TestGrepReachesCoreDirs:
    """真实仓库守卫（2026-08-25 露娜事故回归）：全项目 grep 必须能命中 teaching/。

    修复前 docs/ 下未 skip 的调研镜像树（约 4.8 万文件）先于 engine/teaching 被遍历，
    扫描文件数超预算提前停止 → 核心目录永远搜不到。"""

    def test_full_scan_hits_teaching(self):
        import luna_agent.engine.tools as engine_tools_mod
        from luna_agent.engine.tools import make_engine_tools

        root = str(Path(engine_tools_mod.__file__).resolve().parent.parent)
        tools = {t.name: t for t in make_engine_tools(root)}
        out = tools["grep"].handler({"pattern": "TeachingSkillStore"})
        assert "已停止" not in out, "全项目扫描不应超预算停止（docs 镜像树未 skip？）"
        assert "teaching\\teaching_skill.py" in out or "teaching/teaching_skill.py" in out


class TestGrepCancel:
    """v2.16：cancel_event 置位 → grep 立即中断（不再卡死、可被停止按钮打断）。"""

    def test_cancelled_returns_interrupted(self, tmp_path, tools):
        import threading

        big = tmp_path / "big"
        big.mkdir()
        for i in range(50):
            (big / f"f{i}.txt").write_text("haystack\n", encoding="utf-8")
        ev = threading.Event()
        ev.set()  # 请求前已取消
        set_tool_cancel(ev)
        try:
            out = tools["grep"].handler({"pattern": "haystack"})
        finally:
            set_tool_cancel(None)
        assert "已中断" in out

    def test_no_cancel_normal_scan(self, tmp_path, tools):
        (tmp_path / "ok.txt").write_text("haystack\n", encoding="utf-8")
        set_tool_cancel(None)
        out = tools["grep"].handler({"pattern": "haystack"})
        assert "ok.txt" in out
