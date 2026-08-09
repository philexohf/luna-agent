"""GleamLM 教学智能体 — 独立运行，不依赖 opencode。

三层解耦:
  - prompts/   教学人设与教学方法（纯文本，可独立编辑）
  - core/      智能体运行时（LLM 后端 / 工具 / 主循环 / 上下文 / 安全）
  - cli/server 双端入口
"""

from __future__ import annotations

__version__ = "0.1.0"
