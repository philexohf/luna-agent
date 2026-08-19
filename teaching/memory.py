"""会话记忆 — 长记忆沉淀高频报错 / 新手坑 / 优化案例。

轻量化实现:
  - memory/ 目录下每个条目一个 markdown 文件，文件名 = 话题关键词（如 dpo-rejected.md）
  - save() 追加 / 新建条目
  - search() 按文件名关键词 + 内容匹配，返回最相关的 max_hits 条
  - 注入到 system prompt 的「记忆索引」，agent 解读代码前先查记忆，不凭空编造

设计取舍：不做向量库。条目量小（几十到几百），关键词匹配足够；
向量库是未来条目量上去后的升级路径。
"""

import os
import re

from luna_agent.engine.storage import MemoryBackend, MemoryHit


class MemoryStore(MemoryBackend):
    def __init__(
        self,
        project_root: str,
        memory_dir: str = "luna_agent/memory",
        max_hits: int = 3,
        namespace: str = "",
        user_id: str = "default",
    ):
        self.root = os.path.abspath(project_root)
        self.memory_dir = memory_dir
        self.user_id = user_id
        self.max_hits = max_hits
        self.namespace = namespace
        self._content_cache: dict[str, tuple[float, str]] = {}  # path -> (mtime, content)
        self._set_base()

    def _set_base(self) -> None:
        """按当前 namespace + user_id 计算存储目录（双层存储，ADR #19）。

        导师层：memory/<namespace>/learner/<user_id>/（导师×学员个性化 L2 记忆，gitignore）；
        导师人格档案（*-profile.md / *-story.md）在 memory/<namespace>/ 级，随仓库提交。
        空 namespace 直接拒绝——避免调用方漏设 namespace 时记忆静默串到公共区
        memory/learner/（该目录还不匹配 .gitignore 的 memory/*/learner/ 模式）。
        """
        if not self.namespace:
            raise ValueError("MemoryStore 缺少 namespace（导师 id）——记忆库必须按导师隔离，不允许落到公共目录")
        parent = os.path.join(self.root, self.memory_dir, self.namespace)
        user_dir = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", str(self.user_id)).strip("-").lower() or "default"
        self.base = os.path.join(parent, "learner", user_dir)
        os.makedirs(self.base, exist_ok=True)
        self._content_cache = {}  # 目录切换后清空缓存

    def set_namespace(self, namespace: str) -> None:
        """切换记忆库命名空间（用于四人格各自独立的长期记忆）。"""
        self.namespace = namespace
        self._set_base()

    # ---------- 条目管理 ----------

    def _topic_path(self, topic: str) -> str:
        safe = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", topic.strip()).strip("-").lower()
        if not safe:
            safe = "misc"
        return os.path.join(self.base, f"{safe}.md")

    def _read(self, path: str) -> str:
        """带 mtime 缓存读取：文件未变直接返回，避免 search 反复读盘。"""
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            return ""
        cached = self._content_cache.get(path)
        if cached is not None and cached[0] == mtime:
            return cached[1]
        with open(path, encoding="utf-8", errors="replace") as f:
            content = f.read()
        self._content_cache[path] = (mtime, content)
        return content

    def _invalidate(self, topic: str) -> None:
        self._content_cache.pop(self._topic_path(topic), None)

    def save(self, topic: str, content: str, append: bool = True) -> str:
        """保存记忆条目。append=True 时在已有文件末尾追加（用于迭代沉淀）。"""
        path = self._topic_path(topic)
        os.makedirs(self.base, exist_ok=True)
        header = f"# {topic}\n"
        block = f"\n## {__import__('time').strftime('%Y-%m-%d %H:%M')}\n{content.strip()}\n"
        if not os.path.isfile(path):
            body = header + block
            with open(path, "w", encoding="utf-8") as f:
                f.write(body)
        elif append:
            with open(path, "a", encoding="utf-8") as f:
                f.write(block)
        else:
            with open(path, "w", encoding="utf-8") as f:
                f.write(header + block)
        self._invalidate(topic)
        return path

    def topics(self) -> list[str]:
        return [os.path.splitext(f)[0] for f in os.listdir(self.base) if f.endswith(".md")]

    def delete(self, topic: str) -> bool:
        path = self._topic_path(topic)
        if os.path.isfile(path):
            os.remove(path)
            self._invalidate(topic)
            return True
        return False

    # ---------- 检索 ----------

    def _score_topic(self, topic: str, query: str) -> int:
        """话题名匹配打分：查询词出现在话题名中得高分。"""
        q_tokens = {w for w in re.findall(r"[\w\u4e00-\u9fff]+", query.lower()) if len(w) >= 2}
        t_tokens = set(re.findall(r"[\w\u4e00-\u9fff]+", topic.lower()))
        if not q_tokens:
            return 0
        overlap = len(q_tokens & t_tokens)
        full = 1 if query.lower() in topic.lower() else 0
        return overlap * 2 + full * 5

    def search(self, query: str) -> list[MemoryHit]:
        """按话题名关键词 + 内容匹配检索，返回按得分降序的条目。"""
        hits: list[MemoryHit] = []
        for fname in sorted(os.listdir(self.base)):
            if not fname.endswith(".md"):
                continue
            topic = os.path.splitext(fname)[0]
            path = os.path.join(self.base, fname)
            content = self._read(path)
            score = self._score_topic(topic, query)
            # 内容关键词加分（轻度）
            for kw in re.findall(r"[\w\u4e00-\u9fff]{2,}", query.lower()):
                if kw in content.lower():
                    score += 1
            if score > 0:
                hits.append(MemoryHit(topic=topic, content=content, score=score))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[: self.max_hits]

    def search_text(self, query: str) -> list[MemoryHit]:
        """把命中的条目内容截断为可注入的摘要。"""
        hits = self.search(query)
        for h in hits:
            if len(h.content) > 1500:
                h.content = h.content[:1500] + "\n...(截断)"
        return hits

    def as_index(self) -> str:
        """话题索引，注入 system prompt 让 agent 知道有哪些记忆。"""
        topics = self.topics()
        if not topics:
            return "（暂无沉淀记忆）"
        return "\n".join(f"- {t}" for t in topics)
