"""操作日志 — 记录 agent 思考、工具调用、修改、运行结果，供复盘。

轻量实现：logging 模块 + 按天轮转文件。同时暴露 memory 注入点。
"""

from __future__ import annotations

import logging
import os
from logging.handlers import TimedRotatingFileHandler


def setup_logger(
    project_root: str,
    log_dir: str = "luna_agent/logs",
    log_file: str = "luna_agent.log",
    level: str = "INFO",
    enabled: bool = True,
) -> logging.Logger:
    logger = logging.getLogger("luna_agent")
    if logger.handlers:
        return logger
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not enabled:
        logger.disabled = True
        return logger

    dir_path = os.path.join(project_root, log_dir)
    os.makedirs(dir_path, exist_ok=True)
    file_path = os.path.join(dir_path, log_file)

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    handler = TimedRotatingFileHandler(file_path, when="midnight", backupCount=7, encoding="utf-8")
    handler.setFormatter(fmt)
    logger.addHandler(handler)

    # 控制台只显示 WARN+，避免刷屏
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    console.setFormatter(fmt)
    logger.addHandler(console)
    logger.propagate = False
    return logger
