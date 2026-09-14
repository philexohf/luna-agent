"""RAG 测试 — engine/rag.py（CJK 分词 / BM25 / 分块 / 纯 BM25 检索路径，不加载 embedding 模型）。"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luna_agent.engine.rag import SimpleRetriever, _tokenize, chunk_by_sections  # noqa: E402


class TestTokenize:
    def test_cjk_bigram(self):
        assert "注意" in _tokenize("注意力机制")
        assert "意力" in _tokenize("注意力机制")

    def test_shared_bigram_across_terms(self):
        """「注意力」与「注意力机制」共享词项，BM25 可命中。"""
        a = set(_tokenize("注意力"))
        b = set(_tokenize("注意力机制"))
        assert a & b  # 非空交集

    def test_latin_words(self):
        assert "transformer" in _tokenize("Transformer 架构")

    def test_mixed(self):
        toks = _tokenize("loss 曲线")
        assert "loss" in toks


class TestSimpleRetriever:
    def test_ranking_matches_relevant_doc(self):
        r = SimpleRetriever()
        r.add_documents([
            "Transformer 注意力机制 自回归 解码器",
            "卷积神经网络 图像分类 池化层",
            "Python 列表推导式 生成器",
        ])
        hits = r.retrieve("注意力机制", top_k=3)
        assert hits[0][0] == 0  # 最相关文档排第一

    def test_empty_query_no_crash(self):
        r = SimpleRetriever()
        r.add_documents(["hello world"])
        assert r.retrieve("", top_k=2) == []

    def test_single_document(self):
        r = SimpleRetriever()
        r.add_documents(["只有一篇文档"])
        hits = r.retrieve("文档", top_k=5)
        assert len(hits) == 1
        assert hits[0][1] > 0  # 有非零得分


class TestChunkBySections:
    def test_single_short_doc_single_chunk(self):
        chunks = chunk_by_sections("只有一段内容。", max_chars=1200)
        assert len(chunks) == 1
        assert chunks[0].text.strip() == "只有一段内容。"

    def test_long_doc_splits(self):
        text = "词" * 500
        chunks = chunk_by_sections(text, max_chars=100, overlap=10)
        assert len(chunks) > 1
        assert all(len(c.text) <= 100 + 10 for c in chunks)

    def test_overlap_keeps_context(self):
        text = "词" * 300
        chunks = chunk_by_sections(text, max_chars=100, overlap=20)
        # 相邻块应有重叠内容
        overlaps = set(chunks[0].text) & set(chunks[1].text)
        assert overlaps


class TestKnowledgeBaseBM25Only:
    def test_search_without_embedding(self, tmp_path):
        """encoder 缺失时回退纯 BM25（_EmptyVector），检索仍可用。"""
        from luna_agent.engine.rag import KnowledgeBase

        rag_dir = tmp_path / "RAG"
        rag_dir.mkdir()
        (rag_dir / "lecture.md").write_text(
            "# 第1章 注意力机制\n\n注意力机制是 Transformer 的核心。\n\n# 第2章 卷积\n\n卷积适合图像。",
            encoding="utf-8",
        )
        kb = KnowledgeBase(str(tmp_path), rag_dir="RAG", model_name="", encoder=None)
        hits = kb.search("注意力机制", top_k=2)
        assert len(hits) > 0
        assert hits[0].section
        assert "注意力" in hits[0].text or "Transformer" in hits[0].text

    def test_as_index_lists_files(self, tmp_path):
        from luna_agent.engine.rag import KnowledgeBase

        rag_dir = tmp_path / "RAG"
        rag_dir.mkdir()
        (rag_dir / "doc.md").write_text("# 标题A\n\n内容。\n\n# 标题B\n\n内容。", encoding="utf-8")
        kb = KnowledgeBase(str(tmp_path), rag_dir="RAG", model_name="", encoder=None)
        idx = kb.as_index()
        assert "doc.md" in idx

    def test_empty_rag_dir(self, tmp_path):
        from luna_agent.engine.rag import KnowledgeBase

        kb = KnowledgeBase(str(tmp_path), rag_dir="RAG", model_name="", encoder=None)
        assert kb.search("任意查询") == []
        assert "空" in kb.as_index()

    def test_encoder_none_means_bm25_only_no_model_import(self, tmp_path):
        """encoder=None 且 model_name 为空 → 纯 BM25，绝不触发 torch/transformers 重依赖导入。

        （2026-09-15 排查）：此前 `encoder or BGEEncoder(model_name)` 会把 None 替换成真 encoder，
        search/load 意外同步 import transformers（>4s），在 Windows 长运行进程中首次加载
        pyarrow C 扩展时概率性 access violation（pytest 全量跑稳定复现）。
        """
        import sys

        from luna_agent.engine.rag import KnowledgeBase

        rag_dir = tmp_path / "RAG"
        rag_dir.mkdir()
        (rag_dir / "a.md").write_text("# 标题\n\n注意力机制内容。", encoding="utf-8")
        kb = KnowledgeBase(str(tmp_path), rag_dir="RAG", model_name="", encoder=None)
        assert kb.encoder is None
        hits = kb.search("注意力", top_k=1)
        assert hits
        assert "transformers" not in sys.modules
        assert "torch" not in sys.modules


class TestRecursiveScan:
    """教材按「科目/册/单元」分子目录是最自然的组织方式；非递归扫描会整个忽略子目录，
    表现为「明明放了教材，模型说知识库是空的」。本类锁死递归行为。"""

    @staticmethod
    def _make_tree(root):
        (root / "RAG" / "数学" / "六上").mkdir(parents=True)
        (root / "RAG" / "英语").mkdir(parents=True)
        (root / "RAG" / "数学" / "六上" / "第1单元.md").write_text(
            "## 分数乘法\n\n分数乘整数：分子与整数相乘。", encoding="utf-8"
        )
        (root / "RAG" / "英语" / "Unit1.md").write_text(
            "## Unit 1\n\nWhere is the museum?", encoding="utf-8"
        )
        (root / "RAG" / "顶层.md").write_text("## 顶层\n\n概念A。", encoding="utf-8")
        (root / "RAG" / "英语" / "notes.txt").write_text("txt 也算文档", encoding="utf-8")
        (root / "RAG" / "英语" / "cover.png").write_bytes(b"\x89PNG\r\n")

    def test_iter_rag_docs_recursive_sorted_and_filtered(self, tmp_path):
        from luna_agent.engine.rag import iter_rag_docs

        self._make_tree(tmp_path)
        docs = iter_rag_docs(str(tmp_path / "RAG"))
        assert docs == sorted(docs)
        assert "数学/六上/第1单元.md" in docs
        assert "英语/Unit1.md" in docs
        assert "顶层.md" in docs
        assert "英语/notes.txt" in docs  # .txt 同为文档类型
        assert not any(d.endswith(".png") for d in docs)

    def test_nested_docs_are_indexed_with_path_label(self, tmp_path):
        from luna_agent.engine.rag import KnowledgeBase

        self._make_tree(tmp_path)
        kb = KnowledgeBase(str(tmp_path), rag_dir="RAG", model_name="", encoder=None)
        assert kb.load() > 0
        labels = {c.section for c in kb.chunks}
        assert any(lab.startswith("数学/六上/第1单元.md#") for lab in labels), labels
        hits = kb.search("分数乘法", top_k=1)
        assert hits and hits[0].section.startswith("数学/六上/")

    def test_only_subdirs_is_not_treated_as_docless(self, tmp_path):
        """顶层无文档、只有子目录时不能判为「无文档」（agent 装配层用同一函数判定）。"""
        from luna_agent.engine.rag import KnowledgeBase, iter_rag_docs

        (tmp_path / "RAG" / "数学").mkdir(parents=True)
        (tmp_path / "RAG" / "数学" / "a.md").write_text("## A\n\n内容。", encoding="utf-8")
        assert iter_rag_docs(str(tmp_path / "RAG"))
        kb = KnowledgeBase(str(tmp_path), rag_dir="RAG", model_name="", encoder=None)
        assert kb.load() > 0

    def test_as_index_declares_truncation_explicitly(self, tmp_path):
        """静默截断会被误读成「不存在」——超出上限必须显式说明总数。"""
        from luna_agent.engine.rag import KnowledgeBase

        self._make_tree(tmp_path)
        kb = KnowledgeBase(str(tmp_path), rag_dir="RAG", model_name="", encoder=None)
        truncated = kb.as_index(max_sections=1)
        assert "仅列出前 1 个" in truncated
        assert "rag_search" in truncated
        assert "仅列出前" not in kb.as_index()

    def test_source_mtime_sees_nested_updates(self, tmp_path):
        """嵌套文档的改动必须能触发索引重建（mtime 要递归取）。"""
        import os
        import time

        from luna_agent.engine.rag import KnowledgeBase

        self._make_tree(tmp_path)
        kb = KnowledgeBase(str(tmp_path), rag_dir="RAG", model_name="", encoder=None)
        before = kb._source_mtime()
        nested = tmp_path / "RAG" / "数学" / "六上" / "第1单元.md"
        time.sleep(0.01)
        os.utime(nested, None)
        assert kb._source_mtime() > before
