"""存储后端抽象协议 — 定义 MemoryStore 和 SessionManager 的接口契约。

当前实现：FileBackend（磁盘文件读写）。
将来可替换为 PostgresBackend / RedisBackend 等，调用方只依赖 ABC 接口。

参见 ADR-0013（商业化架构对标调研）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass
class MemoryHit:
    topic: str
    content: str
    score: int = 0


class MemoryBackend(ABC):
    """记忆存储后端抽象。

    当前参考实现：teaching/memory.py MemoryStore（文件后端）。
    """

    @abstractmethod
    def save(self, topic: str, content: str, append: bool = True) -> str: ...

    @abstractmethod
    def search(self, query: str) -> list[MemoryHit]: ...

    @abstractmethod
    def topics(self) -> list[str]: ...

    @abstractmethod
    def delete(self, topic: str) -> bool: ...

    @abstractmethod
    def set_namespace(self, namespace: str) -> None: ...


class SessionBackend(ABC):
    """会话存储后端抽象。

    当前参考实现：teaching/session.py SessionManager（文件后端）。
    """

    @abstractmethod
    def save(self, messages: list[dict[str, Any]], style: str, phase: str, title: str,
             compaction: dict[str, Any] | None = None) -> str: ...

    @abstractmethod
    def load(self, session_id: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def list_sessions(self, style: str | None = None) -> list[dict[str, Any]]: ...

    @abstractmethod
    def delete(self, session_id: str) -> bool: ...

    @abstractmethod
    def load_autosave(self, style: str) -> dict[str, Any] | None: ...

    @abstractmethod
    def save_autosave(self, messages: list[dict[str, Any]], style: str, phase: str, title: str,
                      compaction: dict[str, Any] | None = None,
                      mode: str = "teaching") -> str: ...

    @abstractmethod
    def clear_autosave(self, style: str | None = None) -> None: ...

    @abstractmethod
    def export_markdown(self, session_id: str) -> str | None: ...
