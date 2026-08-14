"""GleamLM 露娜智能体 — 独立运行，不依赖 opencode。

四层解耦:
  - prompts/    教学人设与教学方法（纯文本，可独立编辑）
  - core/       智能体运行时（LLM 后端 / 工具 / 主循环 / 上下文 / 安全）
  - teaching/   学科教学领域（数学/语文/英语出题判题，core 不携带学科知识）
  - cli/server  双端入口
"""

__version__ = "0.1.0"
