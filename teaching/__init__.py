"""教学领域模块 — 学科出题/判题的教学专用逻辑。

架构原则（Phase B，2026-08-19）：engine/ 只放通用框架（agent 循环、工具注册、安全、LLM 等），
教学专用代码（数学/语文/英语的出题与判题）放本包——engine 不携带任何具体学科知识。
"""

from .chinese import chinese_quiz, chinese_verify
from .english import build_instruction_block, english_quiz_handler, validate_request
from .math import math_calc, math_problem, math_verify

__all__ = [
    "chinese_quiz",
    "chinese_verify",
    "math_calc",
    "math_verify",
    "math_problem",
    "build_instruction_block",
    "english_quiz_handler",
    "validate_request",
]
