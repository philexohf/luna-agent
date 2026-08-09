"""上下文装配 — 构建教学 system prompt 与项目知识索引。

在系统提示中注入:
  - 项目根路径（工具相对路径的基准）
  - CONTEXT.md 领域术语表（精简版）
  - docs/ 目录索引（让智能体知道有哪些知识体系文档可读）

设计取舍：默认只注入轻量索引，完整文档由智能体按需 read ——
避免把大文档全部塞进上下文导致 token 浪费与注意力分散。
"""

from __future__ import annotations

import os
from pathlib import Path

CONTEXT_MD = "CONTEXT.md"
DOCS_DIR = "docs"
MAX_CONTEXT_SNIPPET = 4000  # CONTEXT.md 注入上限（字符）


def agent_root() -> str:
    """智能体包根（luna_agent/）：所有自带资源与运行时数据均以它为准，随包移动。"""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_project_root(start: str | None = None) -> str:
    """确定教学目标项目根。

    默认（start=None）返回智能体包根（完全自包含：教学素材 CONTEXT.md/docs 已随包携带）；
    显式传 start 时保留旧逻辑——向上查找含 CONTEXT.md 的目录（兼容外部教学项目）。
    """
    if start is None:
        return agent_root()
    cur = Path(start).resolve()
    for parent in [cur, *cur.parents]:
        if (parent / CONTEXT_MD).exists():
            return str(parent)
    return str(cur)


def load_context_snippet(project_root: str) -> str:
    """读取 CONTEXT.md 关键部分。优先取『核心架构』与『Repo Architecture』段落。"""
    path = Path(project_root) / CONTEXT_MD
    if not path.exists():
        return "（未找到 CONTEXT.md）"
    text = path.read_text(encoding="utf-8")
    # 只保留前几段关键词密集区，控制 token
    if len(text) > MAX_CONTEXT_SNIPPET:
        return text[:MAX_CONTEXT_SNIPPET] + "\n...(截断，需要完整版请 read CONTEXT.md)"
    return text


def build_docs_index(project_root: str) -> str:
    """列出 docs/ 目录下的知识体系文档，作为教学索引。"""
    docs = Path(project_root) / DOCS_DIR
    if not docs.is_dir():
        return "（无 docs/ 目录）"
    lines = []
    for f in sorted(docs.iterdir()):
        if f.suffix.lower() in {".md", ".txt", ".rst"}:
            try:
                title = f.read_text(encoding="utf-8", errors="replace").strip().splitlines()[0].strip()
            except OSError:
                title = ""
            lines.append(f"- docs/{f.name}  {title}")
    return "\n".join(lines) if lines else "（docs/ 无文档）"


def build_system_prompt(project_root: str, persona: str, extra_skills: str = "") -> str:
    """组装最终 system prompt。"""
    snippet = load_context_snippet(project_root)
    docs_index = build_docs_index(project_root)
    return f"""{persona}

# 项目知识索引（来自 CONTEXT.md 摘要）

{snippet}

# docs/ 知识体系文档（讲解时优先引用，可 read 全文）

{docs_index}

# 环境信息

- 项目根目录: {project_root}
- 工具的相对路径均基于项目根目录。
{extra_skills}
"""
