"""RAG 知识库 — 教程文档检索增强（BM25 + 向量双路召回 + RRF 融合）。

对齐工业级 RAG 链路:
  Chunking（结构感知）→ Retrieval（BM25 + Dense 双路）→ Fusion（RRF）→ Generation

自包含原则:
  - BM25 检索器复制自 gleamlm/rag/retriever.py，不 import（便于独立拆分新项目）
  - 中文分词零依赖：CJK 双字符 n-gram（jieba 可作升级路径）
  - 向量检索用 BAAI/bge-small-zh-v1.5（本地 HF 缓存，CPU 可跑，无需联网）

流程:
  KnowledgeBase.load()   扫描 RAG/*.md → 按标题分块（携带章节元数据）→ 建双索引
  KnowledgeBase.search() BM25 召回 + 向量召回 → RRF 融合 → top_k（带来源章节）
"""

import math
import os
import re
import threading
from collections import Counter
from dataclasses import dataclass
from typing import Optional

# ═══════════════════════════════════════════════════════════════════════
# Chunking — 结构感知分块
# ═══════════════════════════════════════════════════════════════════════
# 字符硬切会切断句子与章节标题，且丢失溯源。工业级做法是结构感知：
#   先按 markdown 标题（## / ###）切到小节，小节内超长再按字符 fallback。
# 每个块携带 (section, text)，检索命中可定位「来自 6.4 节」。
# ═══════════════════════════════════════════════════════════════════════


@dataclass
class Chunk:
    section: str  # 来源章节（如 "6.4 大语言模型的预训练"）
    text: str


_HEADING_RE = re.compile(r"^(#{2,4})\s+(.*)$")


def chunk_by_sections(text: str, max_chars: int = 1200, overlap: int = 100) -> list[Chunk]:
    """按 markdown 标题切块；单块超长按段落/字符 fallback 细分。"""
    lines = text.splitlines()
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in lines:
        m = _HEADING_RE.match(line)
        if m:
            sections.append((_clean_heading(m.group(2)), []))
        sections[-1][1].append(line)

    chunks: list[Chunk] = []
    for title, body_lines in sections:
        body = "\n".join(body_lines).strip()
        if not body:
            continue
        if len(body) <= max_chars:
            chunks.append(Chunk(section=title or "", text=body))
            continue
        # 大块内按段落切，段落仍超长再按字符滑动切
        for para in _split_paragraphs(body):
            if len(para) <= max_chars:
                chunks.append(Chunk(section=title or "", text=para))
            else:
                for piece in _slide(para, max_chars, overlap):
                    chunks.append(Chunk(section=title or "", text=piece))
    return chunks


def _clean_heading(raw: str) -> str:
    return re.sub(r"[#*`**]", "", raw).strip()


def _split_paragraphs(text: str) -> list[str]:
    parts = re.split(r"\n\s*\n", text)
    return [p.strip() for p in parts if p.strip()]


def _slide(text: str, size: int, overlap: int) -> list[str]:
    out, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        out.append(text[start:end])
        if end == len(text):
            break
        start = max(start + size - overlap, end - 1)
    return out


# ═══════════════════════════════════════════════════════════════════════
# 中文分词 — 零依赖 CJK bigram
# ═══════════════════════════════════════════════════════════════════════
# \w+ 对中文会把整句当一个词，「注意力」与「注意力机制」无法共享词项。
# CJK 双字符 n-gram：每个汉字参与相邻 2-gram，「注意力」→ [注意, 意力]，
# 与「注意力机制」→ [注意, 意力, 力机, 机制] 共享前两个词项，BM25 可命中。
# 升级路径：pip install jieba 后替换 _tokenize 即可，无需改动其他逻辑。
# ═══════════════════════════════════════════════════════════════════════

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for piece in re.split(r"([\u4e00-\u9fff]+)", text.lower()):
        if not piece:
            continue
        if _CJK_RE.fullmatch(piece):
            if len(piece) == 1:
                tokens.append(piece)
            else:
                tokens.extend(piece[i : i + 2] for i in range(len(piece) - 1))
        else:
            tokens.extend(re.findall(r"\w+", piece))
    return tokens


# ═══════════════════════════════════════════════════════════════════════
# BM25 — 复制自 gleamlm/rag/retriever.py（精确匹配路）
# ═══════════════════════════════════════════════════════════════════════
# score(q,d) = Σ_t IDF(t) × tf(k1+1) / (tf + k1(1-b+b·|d|/avgdl))
#   k1: TF 饱和强度；b: 长度归一化强度。
# 保留原注释风格，便于作为 RAG 示例独立阅读。
# ═══════════════════════════════════════════════════════════════════════


class SimpleRetriever:
    """基于 BM25 的检索器，零外部依赖。"""

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self.documents: list[str] = []
        self._idf: dict[str, float] = {}
        self._doc_freq: dict[str, int] = {}
        self._doc_lens: list[int] = []
        self._avg_len: float = 0.0
        self._tokenized: list[Counter] = []

    def add_documents(self, docs: list[str]) -> None:
        self.documents = list(docs)
        self._build_index()

    def _build_index(self) -> None:
        self._tokenized = [Counter(_tokenize(d)) for d in self.documents]
        self._doc_lens = [sum(t.values()) for t in self._tokenized]
        self._avg_len = sum(self._doc_lens) / max(len(self._doc_lens), 1)
        all_terms: set[str] = set()
        for t in self._tokenized:
            all_terms.update(t.keys())
        N = len(self.documents)
        self._doc_freq = {term: sum(1 for t in self._tokenized if term in t) for term in all_terms}
        self._idf = {term: math.log(1 + (N - freq + 0.5) / (freq + 0.5) + 1) for term, freq in self._doc_freq.items()}
        for term in self._idf:
            if self._idf[term] < 0:
                self._idf[term] = 0

    def retrieve(self, query: str, top_k: int = 5) -> list[tuple[int, float]]:
        """返回 [(chunk_idx, bm25_score)]，按分数降序。"""
        query_terms = _tokenize(query)
        if not query_terms:
            return []  # 无词项无匹配，避免返回全 0 分文档
        scores = []
        for i, tokenized in enumerate(self._tokenized):
            score = 0.0
            dl = self._doc_lens[i]
            for term in set(query_terms):
                if term not in self._idf:
                    continue
                tf = tokenized.get(term, 0)
                idf = self._idf[term]
                numerator = tf * (self.k1 + 1)
                denominator = tf + self.k1 * (1 - self.b + self.b * dl / self._avg_len)
                score += idf * numerator / denominator
            scores.append((i, score))
        scores.sort(key=lambda x: x[1], reverse=True)
        return scores[:top_k]


# ═══════════════════════════════════════════════════════════════════════
# 向量检索 — BGE 中文 embedding（语义近似路）
# ═══════════════════════════════════════════════════════════════════════
# 模型懒加载：首次 search 才加载（agent 启动不背模型开销）。
# bge-small-zh-v1.5 官方建议 query 加检索指令前缀，提高检索相关性。
# ═══════════════════════════════════════════════════════════════════════

_QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："


class BGEEncoder:
    def __init__(self, model_name: str = "BAAI/bge-small-zh-v1.5"):
        self.model_name = model_name
        self._tokenizer = None
        self._model = None
        self._lock = threading.Lock()

    def loaded(self) -> bool:
        """模型是否已加载（search 据此决定走向量路还是纯 BM25，绝不在调用线程加载）。"""
        return self._model is not None

    def _ensure(self) -> None:
        if self._model is not None:
            return
        with self._lock:
            # 双检锁：warmup 后台线程与检索线程可能并发触发加载——加载必须整体
            # 在锁内完成，否则并发线程各加载一份模型（数 GB 内存，2026-08-20 审核 P2）。
            if self._model is not None:
                return
            import os as _os

            # transformers 5.x 加载后仍会探测 adapter 文件（联网 HEAD），仅靠 local_files_only
            # 无法完全拦截（huggingface_hub 仍会发 HEAD）。进程级禁用网络，彻底阻断。
            for _k in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE",
                       "HF_EVALUATE_OFFLINE", "HF_TRAINER_OFFLINE", "HF_HUB_DISABLE_TELEMETRY"):
                _os.environ.setdefault(_k, "1")
            import torch
            from transformers import AutoModel, AutoTokenizer

            self._tokenizer = AutoTokenizer.from_pretrained(self.model_name, local_files_only=True)
            self._model = AutoModel.from_pretrained(self.model_name, local_files_only=True)
            self._model.eval()

    def encode(self, texts: list[str], batch_size: int = 32) -> list[list[float]]:
        """编码文本 → 归一化向量列表。供索引构建与 query 共用。"""
        import torch
        import torch.nn.functional as F

        self._ensure()
        vectors: list[list[float]] = []
        with torch.no_grad():
            for i in range(0, len(texts), batch_size):
                batch = texts[i : i + batch_size]
                inputs = self._tokenizer(
                    batch, padding=True, truncation=True, max_length=512, return_tensors="pt"
                )
                output = self._model(**inputs)
                cls = output.last_hidden_state[:, 0]  # bge 系列用 CLS pooling
                cls = F.normalize(cls, p=2, dim=-1)
                vectors.extend(cls.tolist())
        return vectors

    def encode_query(self, query: str) -> list[float]:
        return self.encode([_QUERY_INSTRUCTION + query])[0]

    def warmup(self) -> None:
        """后台预加载模型，避免首次检索时的长时间阻塞。幂等：已加载则直接返回。"""
        self._ensure()


class VectorIndex:
    """归一化向量索引，余弦相似度 = 内积。"""

    def __init__(self, encoder: BGEEncoder):
        self.encoder = encoder
        self._vecs: list[list[float]] = []
        self._n = 0

    def add(self, texts: list[str]) -> None:
        for v in self.encoder.encode(texts):
            self._vecs.append(v)
        self._n = len(self._vecs)

    def vectors(self) -> list[list[float]]:
        return self._vecs

    def set_vectors(self, vecs: list[list[float]]) -> None:
        self._vecs = list(vecs)
        self._n = len(self._vecs)

    def search(self, query: str, top_k: int = 5) -> list[tuple[int, float]]:
        import numpy as np

        if self._n == 0:
            return []
        qv = np.asarray(self.encoder.encode_query(query), dtype=np.float64)
        mat = np.asarray(self._vecs, dtype=np.float64)
        sims = mat @ qv
        idx = sims.argsort()[::-1][:top_k]
        return [(int(i), float(sims[i])) for i in idx]


# ═══════════════════════════════════════════════════════════════════════
# RRF 融合 — 多路召回排序
# ═══════════════════════════════════════════════════════════════════════
# RRF: score(d) = Σ_路 1/(k + rank_路(d))。k 取 60（工业标准）。
# 优点: 无需跨路分数归一化，仅用排序位置，对分数尺度不敏感。
# ═══════════════════════════════════════════════════════════════════════

_RRF_K = 60


def _rrf_merge(*rankings: list[tuple[int, float]]) -> list[int]:
    fused: dict[int, float] = {}
    for ranking in rankings:
        for rank, (doc_idx, _score) in enumerate(ranking):
            fused[doc_idx] = fused.get(doc_idx, 0.0) + 1.0 / (_RRF_K + rank)
    return sorted(fused, key=lambda i: fused[i], reverse=True)


@dataclass
class RagHit:
    section: str
    text: str
    score: float  # RRF 融合分
    bm25: float
    vector: float


# ═══════════════════════════════════════════════════════════════════════
# KnowledgeBase — 对外统一入口
# ═══════════════════════════════════════════════════════════════════════
# 索引持久化：CPU 上向量编码 580 chunk 约 90s，每次重启重建不可用。
# 首次构建落盘到 luna_agent/rag_index/（向量 .npy + 分块 .json），# 源文档未变更时 load 直接读缓存（<1s）；变更时按 mtime 自动重建。
# ═══════════════════════════════════════════════════════════════════════


class _EmptyVector:
    """向量索引不可用时的占位：任何检索返回空，仅 BM25 参与融合。"""

    def search(self, query: str, top_k: int = 5) -> list[tuple[int, float]]:
        return []

    def add(self, texts: list[str]) -> None:
        pass

    def vectors(self) -> list[list[float]]:
        return []

    def set_vectors(self, vecs: list[list[float]]) -> None:
        pass


_DOC_EXTS = (".md", ".txt")


def iter_rag_docs(directory: str) -> list[str]:
    """递归收集 RAG 目录下的 .md/.txt，返回相对路径（斜杠统一为 /），已排序。

    必须递归：教材按「科目/册/单元」分子目录是最自然的组织方式，
    而非递归的 os.listdir 会让整个子目录**被静默忽略** —— 索引为空、
    mtime 也不变（不触发重建），表现为「明明放了教材，模型说知识库是空的」。
    （2026-09-14：该缺陷同时存在于 KnowledgeBase 与 agent 装配层的 RAG 启用判定。）
    """
    if not os.path.isdir(directory):
        return []
    out: list[str] = []
    for root, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fname in sorted(files):
            if fname.lower().endswith(_DOC_EXTS):
                rel = os.path.relpath(os.path.join(root, fname), directory)
                out.append(rel.replace(os.sep, "/"))
    return sorted(out)


class KnowledgeBase:
    def __init__(
        self,
        project_root: str,
        rag_dir: str = "RAG",
        model_name: str = "BAAI/bge-small-zh-v1.5",
        top_k: int = 4,
        chunk_max: int = 1200,
        chunk_overlap: int = 100,
        encoder: Optional[BGEEncoder] = None,
        cache_dir: str = "rag_index",
        index_max_sections: int = 200,
    ):
        self.root = os.path.abspath(project_root)
        self.rag_dir = rag_dir
        self.top_k = top_k
        self.chunk_max = chunk_max
        self.chunk_overlap = chunk_overlap
        self.encoder: Optional[BGEEncoder] = encoder
        # encoder=None 时语义是「不提供 encoder」：只有 model_name 非空才装配默认 BGEEncoder。
        # 不能 `encoder or BGEEncoder(model_name)`——会把「无 embedding」误解成真模型，
        # search/load 意外同步 import torch/transformers（>4s），Windows 长运行进程首载 pyarrow
        # C 扩展时概率性 access violation（2026-09-15 排查，见 test_rag 回归用例）。
        if self.encoder is None and model_name:
            self.encoder = BGEEncoder(model_name)
        self.cache_dir = os.path.join(self.root, cache_dir)
        # as_index 的列出上限（见 as_index 注释：截断必须显式声明，不能静默）
        self.index_max_sections = index_max_sections
        self.chunks: list[Chunk] = []
        self.bm25 = SimpleRetriever()
        self.vector = VectorIndex(self.encoder) if self.encoder is not None else _EmptyVector()
        self._loaded = False
        self._warm: bool | None = None  # None=未预热 True=预热完成 False=预热失败

    def is_warm(self) -> bool:
        return bool(self._warm)

    def warmup(self) -> None:
        """后台预加载 embedding 模型与向量索引。幂等；失败不影响后续按需加载。"""
        if self._warm:
            return
        try:
            self.encoder.warmup()
            self.load(rebuild=True)
            self._warm = True
        except Exception:  # noqa: BLE001
            self._warm = False

    # ---------- 索引构建 ----------

    def _source_mtime(self) -> float:
        directory = os.path.join(self.root, self.rag_dir)
        latest = 0.0
        for rel in iter_rag_docs(directory):
            latest = max(latest, os.path.getmtime(os.path.join(directory, rel)))
        return latest

    def _build_from_scratch(self) -> int:
        directory = os.path.join(self.root, self.rag_dir)
        docs: list[tuple[str, str]] = []
        for rel in iter_rag_docs(directory):
            path = os.path.join(directory, rel)
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    text = f.read()
            except OSError:
                continue
            docs.append((rel, text))

        self.chunks = []
        for fname, text in docs:
            for c in chunk_by_sections(text, max_chars=self.chunk_max, overlap=self.chunk_overlap):
                label = f"{fname}#{c.section}" if c.section else fname
                self.chunks.append(Chunk(section=label, text=c.text))

        texts = [c.text for c in self.chunks]
        self.bm25.add_documents(texts)
        try:
            self.vector.add(texts)
        except Exception:  # noqa: BLE001 - 向量索引失败不阻断 BM25 可用
            # 失败即替换为空向量索引：残留部分向量会让每次检索重复尝试加载模型（审核 P2）
            self.vector = _EmptyVector()
            self._persist_bm25_only()
            return len(self.chunks)
        self._persist()
        return len(self.chunks)

    def _persist_bm25_only(self) -> None:
        """向量索引构建失败时，仅持久化 chunks，检索走纯 BM25。"""
        import json

        os.makedirs(self.cache_dir, exist_ok=True)
        with open(os.path.join(self.cache_dir, "chunks.json"), "w", encoding="utf-8") as f:
            json.dump([{"section": c.section, "text": c.text} for c in self.chunks], f, ensure_ascii=False)
        with open(os.path.join(self.cache_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"mtime": self._source_mtime(), "count": len(self.chunks)}, f)

    def _persist(self) -> None:
        import json

        os.makedirs(self.cache_dir, exist_ok=True)
        with open(os.path.join(self.cache_dir, "chunks.json"), "w", encoding="utf-8") as f:
            json.dump([{"section": c.section, "text": c.text} for c in self.chunks], f, ensure_ascii=False)
        import numpy as np

        np.save(os.path.join(self.cache_dir, "vectors.npy"), np.asarray(self.vector.vectors(), dtype=np.float32))
        with open(os.path.join(self.cache_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"mtime": self._source_mtime(), "count": len(self.chunks)}, f)

    def _load_cache(self) -> bool:
        import json

        chunks_path = os.path.join(self.cache_dir, "chunks.json")
        vectors_path = os.path.join(self.cache_dir, "vectors.npy")
        meta_path = os.path.join(self.cache_dir, "meta.json")
        if not all(os.path.isfile(p) for p in (chunks_path, vectors_path, meta_path)):
            return False
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        if meta.get("mtime") != self._source_mtime():
            return False
        import numpy as np

        with open(chunks_path, encoding="utf-8") as f:
            data = json.load(f)
        self.chunks = [Chunk(section=d["section"], text=d["text"]) for d in data]
        try:
            self.vector.set_vectors(np.load(vectors_path, allow_pickle=False).tolist())
        except Exception:  # noqa: BLE001 - 向量缓存损坏时仅用 BM25，不阻断加载
            self.vector = _EmptyVector()
        self.bm25.add_documents([c.text for c in self.chunks])  # BM25 轻量，重建快
        return True

    def load(self, rebuild: bool = True) -> int:
        """扫描 RAG 目录（含子目录）下所有 .md/.txt，结构分块后建 BM25 + 向量双索引。"""
        directory = os.path.join(self.root, self.rag_dir)
        if not iter_rag_docs(directory):
            self._loaded = True
            self._warm = True
            return 0
        if rebuild and self._load_cache():
            self._loaded = True
            self._warm = True
            return len(self.chunks)
        n = self._build_from_scratch()
        self._loaded = True
        self._warm = True
        return n

    # ---------- 检索 ----------

    def search(self, query: str, top_k: Optional[int] = None) -> list[RagHit]:
        if not self._loaded:
            if self.load() == 0:
                return []
        top_k = top_k or self.top_k
        bm25_rank = self.bm25.retrieve(query, top_k=max(top_k * 2, 8))
        # 向量路异常（embedding 模型加载失败/索引损坏）时回退纯 BM25，保证检索可用
        try:
            vec_rank = self.vector.search(query, top_k=max(top_k * 2, 8))
        except Exception:  # noqa: BLE001
            vec_rank = []
        fused = _rrf_merge(bm25_rank, vec_rank)[:top_k]

        # 为每个命中计算真实 RRF 分：两条路径各自的名次倒数加和
        bm25_pos = {i: rank for rank, (i, _) in enumerate(bm25_rank)}
        vec_pos = {i: rank for rank, (i, _) in enumerate(vec_rank)}
        bm25_scores = {i: s for i, s in bm25_rank}
        vec_scores = {i: s for i, s in vec_rank}
        out = []
        for i in fused:
            rrf = 0.0
            if i in bm25_pos:
                rrf += 1.0 / (_RRF_K + bm25_pos[i])
            if i in vec_pos:
                rrf += 1.0 / (_RRF_K + vec_pos[i])
            out.append(
                RagHit(
                    section=self.chunks[i].section,
                    text=self.chunks[i].text,
                    score=rrf,
                    bm25=bm25_scores.get(i, 0.0),
                    vector=vec_scores.get(i, 0.0),
                )
            )
        return out

    def as_index(self, max_sections: int | None = None) -> str:
        """RAG 知识库索引（供注入 prompt / 章节清单展示）。

        截断必须**显式声明**：静默的 `sections[:40]` 会让消费方把「没列出来」
        误判成「不存在」（教材入库后章节数远超上限 → 后半本"消失"）。
        故超出上限时追加一行说明总数，并指向 rag_search。
        """
        if not self._loaded:
            self.load()
        sections: list[str] = []
        for c in self.chunks:
            if c.section and c.section not in sections:
                sections.append(c.section)
        if not sections:
            return "（RAG 知识库为空）"
        limit = self.index_max_sections if max_sections is None else max_sections
        lines = [f"- {s}" for s in sections[:limit]]
        if len(sections) > limit:
            lines.append(
                f"- （索引共 {len(sections)} 个章节，此处仅列出前 {limit} 个；"
                "其余内容仍可检索，请用 rag_search 查询）"
            )
        return "\n".join(lines)
