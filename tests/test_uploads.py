"""上传附件测试 — 校验/提取/存储/读取/注入（v2.13）。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.engine.uploads import (  # noqa: E402
    build_attachment_block,
    delete_upload,
    list_uploads,
    read_upload_handler,
    save_upload,
    upload_text_path,
)

CFG = {"max_size_mb": 10, "max_count": 3, "max_excerpt_chars": 2000, "pdf": True}


class TestSaveUpload:
    def test_text_utf8(self, tmp_path):
        ok, fid, meta = save_upload(str(tmp_path), "笔记.md", "# 标题\n内容".encode("utf-8"), CFG)
        assert ok and meta["file_id"] == fid
        assert meta["ext"] == ".md"
        assert "标题" in meta["preview"]
        assert upload_text_path(str(tmp_path), fid).read_text(encoding="utf-8") == "# 标题\n内容"

    def test_text_gbk(self, tmp_path):
        ok, fid, meta = save_upload(str(tmp_path), "试卷.txt", "语文试卷内容".encode("gbk"), CFG)
        assert ok
        assert "语文试卷" in upload_text_path(str(tmp_path), fid).read_text(encoding="utf-8")

    def test_binary_rejected(self, tmp_path):
        ok, err, meta = save_upload(str(tmp_path), "fake.py", b"\x00\x01binary", CFG)
        assert not ok
        assert "二进制" in err
        assert meta is None

    def test_size_limit(self, tmp_path):
        cfg = {**CFG, "max_size_mb": 1}
        ok, err, _ = save_upload(str(tmp_path), "big.txt", b"x" * (1024 * 1024 + 1), cfg)
        assert not ok and "大小上限" in err

    def test_unsupported_ext(self, tmp_path):
        ok, err, _ = save_upload(str(tmp_path), "movie.mp4", b"data", CFG)
        assert not ok and "不支持的文件类型" in err

    def test_docx_extract_paragraph_and_table(self, tmp_path):
        """v2.18：Word 答题卷（段落 + 表格混合）按 body 顺序提取，试卷批改主流输入。"""
        import io

        from docx import Document

        doc = Document()
        doc.add_paragraph("# 答题卷 - 张三")
        doc.add_paragraph("1. A")
        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "2. 对"
        table.cell(0, 1).text = "3. 3.14"
        table.cell(1, 0).text = "4. 光合作用释放氧气"
        table.cell(1, 1).text = "5. C"
        buf = io.BytesIO()
        doc.save(buf)
        ok, fid, meta = save_upload(str(tmp_path), "答题卷.docx", buf.getvalue(), CFG)
        assert ok and meta["ext"] == ".docx"
        text = upload_text_path(str(tmp_path), fid).read_text(encoding="utf-8")
        assert "# 答题卷 - 张三" in text
        assert "1. A" in text
        # 表格单元格按行列提取且保持顺序
        assert text.index("2. 对") < text.index("3. 3.14") < text.index("4. 光合作用释放氧气") < text.index("5. C")

    def test_docx_corrupt_rejected(self, tmp_path):
        ok, err, meta = save_upload(str(tmp_path), "坏.docx", b"not a real docx file", CFG)
        assert not ok
        assert meta is None

    def test_pdf_extract(self, tmp_path, monkeypatch):
        class FakePage:
            def extract_text(self):
                return "PDF 第一页"

        class FakeReader:
            def __init__(self, path):
                self.pages = [FakePage()]

        fake_pypdf = SimpleNamespace(PdfReader=FakeReader)
        monkeypatch.setitem(sys.modules, "pypdf", fake_pypdf)
        ok, fid, meta = save_upload(str(tmp_path), "doc.pdf", b"%PDF-1.4 fake", CFG)
        assert ok
        assert "PDF 第一页" in upload_text_path(str(tmp_path), fid).read_text(encoding="utf-8")

    def test_pdf_scanned_no_text_layer(self, tmp_path, monkeypatch):
        class FakePage:
            def extract_text(self):
                return ""

        class FakeReader:
            def __init__(self, path):
                self.pages = [FakePage()]

        monkeypatch.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=FakeReader))
        ok, err, _ = save_upload(str(tmp_path), "scan.pdf", b"%PDF-1.4", CFG)
        assert not ok and "扫描件" in err


class TestAttachmentBlock:
    def test_truncation_and_guidance(self, tmp_path):
        _, fid, _ = save_upload(str(tmp_path), "long.txt", "短内容".encode("utf-8"), CFG)
        block = build_attachment_block(str(tmp_path), fid, max_chars=2)
        assert block.startswith(f"[附件 {fid}]")
        assert "read_upload" in block  # 截断时给全文指引

    def test_full_within_limit_no_guidance(self, tmp_path):
        _, fid, _ = save_upload(str(tmp_path), "short.txt", b"hi", CFG)
        block = build_attachment_block(str(tmp_path), fid, max_chars=2000)
        assert block == f"[附件 {fid}]\nhi"

    def test_missing_file_marker(self, tmp_path):
        block = build_attachment_block(str(tmp_path), "deadbeef0000", 2000)
        assert "已删除" in block


class TestReadUpload:
    def test_read_full_text(self, tmp_path):
        _, fid, _ = save_upload(str(tmp_path), "code.py", b"def f():\n    return 1", CFG)
        out = read_upload_handler(str(tmp_path), {"file_id": fid})
        assert "return 1" in out

    def test_missing_file_id(self, tmp_path):
        assert "缺少 file_id" in read_upload_handler(str(tmp_path), {})

    def test_deleted_attachment(self, tmp_path):
        assert "不存在或已删除" in read_upload_handler(str(tmp_path), {"file_id": "deadbeef0000"})


class TestPathTraversalGuard:
    """P1 评审修复：file_id 路径穿越拦截（读链路入口统一 _ID_RE 校验）。"""

    def test_read_rejects_parent_traversal(self, tmp_path):
        out = read_upload_handler(str(tmp_path), {"file_id": "../config"})
        assert "不存在或已删除" in out

    def test_read_rejects_windows_backslash_traversal(self, tmp_path):
        out = read_upload_handler(str(tmp_path), {"file_id": "..\\..\\Windows\\win"})
        assert "不存在或已删除" in out

    def test_attachment_block_rejects_traversal(self, tmp_path):
        block = build_attachment_block(str(tmp_path), "..\\..\\secret", 2000)
        assert "已删除" in block  # 非法 id → 缺失分支，不泄露内容

    def test_long_hex_id_rejected(self, tmp_path):
        # 13 位 hex 不匹配 ^[0-9a-f]{12}$ → 拒绝
        out = read_upload_handler(str(tmp_path), {"file_id": "a" * 13})
        assert "不存在或已删除" in out

    def test_traversal_file_actually_exists_but_still_rejected(self, tmp_path):
        # 攻击者甚至在外面放一个同名 .txt，也不能被读到
        outside = tmp_path / "secret.txt"
        outside.write_text("机密内容", encoding="utf-8")
        out = read_upload_handler(str(tmp_path / "uploads"), {"file_id": "../secret"})
        assert "机密内容" not in out


class TestManageUploads:
    def test_list_and_delete(self, tmp_path):
        _, fid, _ = save_upload(str(tmp_path), "a.txt", "内容A".encode("utf-8"), CFG)
        _, fid2, _ = save_upload(str(tmp_path), "b.md", "内容B".encode("utf-8"), CFG)
        metas = list_uploads(str(tmp_path))
        assert len(metas) == 2
        assert delete_upload(str(tmp_path), fid) is True
        assert delete_upload(str(tmp_path), fid) is False
        assert [m["file_id"] for m in list_uploads(str(tmp_path))] == [fid2]


class TestServerCompose:
    def test_compose_injects_blocks_and_validates_count(self, tmp_path, monkeypatch):
        import luna_agent.server as server_mod

        monkeypatch.setattr(server_mod, "_upload_config", lambda: CFG)
        monkeypatch.setattr(server_mod, "_uploads_dir", lambda: Path(tmp_path))
        _, fid, _ = save_upload(str(tmp_path), "doc.txt", "附件全文内容".encode("utf-8"), CFG)
        ok, msg, image_urls, err = server_mod._compose_attachment_message([fid], "帮我解析")
        assert ok
        assert f"[附件 {fid}]" in msg and "帮我解析" in msg and "附件全文内容" in msg
        assert image_urls == []

        ok2, _, _, err2 = server_mod._compose_attachment_message(["a", "b", "c", "d"], "x")
        assert not ok2 and "上限" in err2
