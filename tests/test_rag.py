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
