"""绘图速写 — render 工具（赫尔墨斯速写）：matplotlib 绘图代码 → PNG 图像，随聊天展示。

教学场景：数学函数图像、物理曲线、科学可视化、编程科数据图。
安全边界（2026-08-16）：ast 白名单（仅绘图域模块 + 禁文件/网络/子进程/系统调用）
→ subprocess 隔离执行（复用 code.py 模式）→ 超时强制终止 → 产物大小/数量限制
→ TTL 清理。容器沙箱落地后升级隔离（§17.2）。
"""

import ast
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import Any

MAX_CODE_CHARS = 4000
DEFAULT_TIMEOUT = 15
MAX_IMAGE_BYTES = 2 * 1024 * 1024
TTL_SECONDS = 24 * 3600
_MAX_OUTPUT_CHARS = 4000
_PLOT_FILENAME = "plot_code.py"

_ALLOWED_ROOT_IMPORTS = {"matplotlib", "numpy", "pandas", "math", "random", "cmath", "scipy"}
_BLOCKED_NAMES = {
    "open", "eval", "exec", "compile", "input", "__import__", "getattr", "setattr",
    "delattr", "globals", "locals", "vars", "breakpoint", "help", "exit", "quit",
    "__builtins__", "__file__", "__name__", "__loader__", "__spec__",
}
_BLOCKED_ATTRS = {
    "system", "popen", "run", "call", "check_output", "Popen",
    "remove", "unlink", "rename", "rmdir", "chdir", "mkdir", "makedirs",
    "environ", "getenv", "putenv", "socket", "connect", "urlopen", "request",
    # 磁盘 IO（v2.15 补漏）：pandas/numpy/scipy 的读写 API 可写任意绝对路径，
    # 绕过 cwd 隔离——render 只需内存数据 + 绘图，这些全部禁止。
    # 产物保存由包装层统一执行（savefig 一并禁止，防用户代码写任意路径）。
    "to_csv", "to_json", "to_excel", "to_parquet", "to_pickle",
    "read_csv", "read_json", "read_excel", "read_pickle", "read_sql", "read_table",
    "savetxt", "loadtxt", "genfromtxt", "fromfile", "tofile",
    "savez", "save", "load", "savemat", "loadmat", "io",
    "savefig",
}

_WRAPPER_TEMPLATE = """\
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
# 中文字体（v2.15）：Windows 微软雅黑/黑体 → Linux Noto/WenQuanYi → 通用回退；
# unicode_minus 关闭后负号用 ASCII 连字符（中文字体常缺 U+2212 字形）
plt.rcParams["font.sans-serif"] = [
    "Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "WenQuanYi Micro Hei",
    "PingFang SC", "Arial Unicode MS", "DejaVu Sans",
]
plt.rcParams["axes.unicode_minus"] = False
import numpy as np
import pandas as pd
import math, random, cmath
try:
    import scipy
except ImportError:
    scipy = None
{code}
if not plt.get_fignums():
    print("NO_FIGURE")
else:
    plt.savefig({out_path!r}, dpi=100, bbox_inches="tight")
"""


def _validate_plot_code(code: str) -> str | None:
    """ast 白名单校验：仅允许绘图域代码。返回错误文案；通过返回 None。"""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"代码语法错误: {e.msg} (line {e.lineno})"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in _ALLOWED_ROOT_IMPORTS:
                    return f"禁止导入模块: {a.name}（仅允许 matplotlib/numpy/pandas/scipy/math/random/cmath）"
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                return "禁止相对导入"
            root = (node.module or "").split(".")[0]
            if root not in _ALLOWED_ROOT_IMPORTS:
                return f"禁止导入模块: {node.module}（仅允许绘图域模块）"
            # scipy 只放行纯计算子模块（stats/optimize/integrate/special/fft 等），
            # scipy.io 是磁盘读写入口（savemat/loadmat），v2.15 禁止
            if root == "scipy" and (node.module or "").startswith("scipy.io"):
                return f"禁止导入模块: {node.module}（scipy.io 为磁盘读写，仅允许纯计算子模块）"
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _BLOCKED_NAMES:
                return f"禁止调用: {node.func.id}（渲染工具仅用于绘图，不允许文件/网络/系统操作）"
            if isinstance(node.func, ast.Attribute) and node.func.attr in _BLOCKED_ATTRS:
                return f"禁止调用: .{node.func.attr}（渲染工具仅用于绘图）"
        elif isinstance(node, ast.Attribute):
            if node.attr in _BLOCKED_ATTRS:
                return f"禁止访问: .{node.attr}（渲染工具仅用于绘图）"
        elif isinstance(node, ast.Name) and node.id in _BLOCKED_NAMES:
            return f"禁止访问: {node.id}"
    return None


def _run_plot_code(code: str, out_path: str, timeout: int) -> tuple[bool, str]:
    """subprocess 隔离执行绘图代码（临时目录 cwd + 超时 + 输出封顶），PNG 落在 out_path。"""
    wrapped = _WRAPPER_TEMPLATE.format(code=code, out_path=out_path)
    with tempfile.TemporaryDirectory(prefix="luna_plot_") as tmp:
        with open(os.path.join(tmp, _PLOT_FILENAME), "w", encoding="utf-8") as f:
            f.write(wrapped)
        try:
            proc = subprocess.Popen(
                [sys.executable, _PLOT_FILENAME],
                cwd=tmp,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except FileNotFoundError:
            return False, "python 解释器不可用"

        out_buf: list[str] = []
        err_buf: list[str] = []
        overflow = threading.Event()

        def _drain(stream, buf: list[str]) -> None:
            try:
                for line in stream:
                    buf.append(line)
                    if sum(len(x) for x in buf) > _MAX_OUTPUT_CHARS:
                        overflow.set()
                        proc.kill()
                        break
            except (ValueError, OSError):
                pass

        t_out = threading.Thread(target=_drain, args=(proc.stdout, out_buf), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, err_buf), daemon=True)
        t_out.start()
        t_err.start()
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            return False, f"绘图执行超时（>{timeout}s）"
        t_out.join(timeout=2)
        t_err.join(timeout=2)
        stderr = "".join(err_buf).strip()
        if overflow.is_set():
            return False, "绘图代码输出超限，已终止"
        if proc.returncode != 0:
            tail = stderr.splitlines()[-1][:300] if stderr else f"退出码 {proc.returncode}"
            return False, f"绘图失败: {tail}"
        if "NO_FIGURE" in "".join(out_buf):
            return False, "代码未创建任何图形（请确保调用了 plt.plot/plt.bar/plt.scatter 等绘图函数）"
        return True, ""


def _cleanup_generated(generated_dir: str, ttl: int = TTL_SECONDS) -> int:
    """TTL 清理过期产物；超量时删除最旧文件（上限 100）。返回删除数。"""
    if not os.path.isdir(generated_dir):
        return 0
    removed = 0
    now = time.time()
    entries = []
    for name in os.listdir(generated_dir):
        p = os.path.join(generated_dir, name)
        if not os.path.isfile(p):
            continue
        try:
            age = now - os.path.getmtime(p)
        except OSError:
            continue
        if age > ttl:
            try:
                os.remove(p)
                removed += 1
            except OSError:
                pass
        else:
            entries.append((os.path.getmtime(p), p))
    entries.sort()
    while len(entries) > 100:  # 数量上限：防止高频调用撑爆目录
        try:
            os.remove(entries.pop(0)[1])
            removed += 1
        except OSError:
            pass
    return removed


def render_handler(args: dict[str, Any], generated_dir: str | None = None) -> str:
    """render 工具 handler：执行 matplotlib 绘图代码，返回图像的 markdown 引用。"""
    code = str(args.get("code", "")).strip()
    if not code:
        return "参数错误: 缺少 code"
    if len(code) > MAX_CODE_CHARS:
        return f"代码过长（> {MAX_CODE_CHARS} 字符）"
    try:
        timeout = int(args.get("timeout", DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    timeout = max(1, min(timeout, 20))

    if generated_dir is None:
        generated_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "generated"
        )
    os.makedirs(generated_dir, exist_ok=True)
    _cleanup_generated(generated_dir)

    err = _validate_plot_code(code)
    if err:
        return (
            f"[render] 代码未通过安全校验: {err}\n"
            "[指令] 向学生解释原因：绘图工具只接受纯绘图代码（matplotlib/numpy 等），"
            "不允许文件读写、网络与系统调用。请改写代码后重试。"
        )

    fname = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.png"
    out_path = os.path.join(generated_dir, fname)
    ok, message = _run_plot_code(code, out_path, timeout)
    if not ok:
        return (
            f"[render] {message}\n"
            "[指令] 结合错误信息讲解原因，引导学生修正绘图代码后重试。"
        )
    if not os.path.isfile(out_path):
        return "[render] 图像生成失败（无产物）"
    size = os.path.getsize(out_path)
    if size > MAX_IMAGE_BYTES:
        try:
            os.remove(out_path)
        except OSError:
            pass
        return "[render] 图像过大（>2MB），已拒绝展示。请降低分辨率或简化图形。"
    if size == 0:
        return "[render] 图像为空"
    return f"[render] 已生成图像：\n![{fname}](/data/generated/{fname})"
