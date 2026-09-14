"""绘图速写 — render 工具（赫尔墨斯速写）：matplotlib 绘图代码 → PNG 图像，随聊天展示。

教学场景：数学函数图像、物理曲线、科学可视化、编程科数据图。
安全边界（2026-08-16）：ast 白名单（仅绘图域模块 + 禁文件/网络/子进程/系统调用）
→ subprocess 隔离执行（复用 code.py 模式）→ 超时强制终止 → 产物大小/数量限制
→ TTL 清理。容器沙箱落地后升级隔离（§17.2）。
"""

import ast
import inspect
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import Any

from luna_agent.engine.path_scope import validate_path_scope
from luna_agent.engine.process_guard import apply_process_memory_limit, release_process_handle

MAX_CODE_CHARS = 4000
DEFAULT_TIMEOUT = 15
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_INPUT_IMAGE_BYTES = 5 * 1024 * 1024
TTL_SECONDS = 24 * 3600
_MAX_OUTPUT_CHARS = 4000
_PLOT_FILENAME = "plot_code.py"
_MAX_RENDER_MEMORY = 1536 * 1024 * 1024  # 1.5GB：正常绘图富余，拦截 OOM 攻击

# 绘图硬依赖（v2.28）：包装模板无条件 import 这三个，模型代码又常用 np/pd。
# render 用 sys.executable 起子进程 ⇒「启动服务用的解释器」直接决定绘图成败：
# 换成没装 matplotlib 的解释器（如只装了主依赖的 .venv），每一次绘图都失败。
_PLOT_REQUIRED = ("matplotlib", "numpy", "pandas")

_ALLOWED_ROOT_IMPORTS = {"matplotlib", "numpy", "pandas", "math", "random", "cmath", "scipy", "cv2"}
# 输入图片扩展名白名单（svg 排除：可内嵌脚本，不进入展示管道）
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
# 魔数嗅探：扩展名 → 头部字节（防把任意文件当图片外发）
_IMAGE_MAGIC = {
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".webp": (b"RIFF",),
    ".bmp": (b"BM",),
    ".gif": (b"GIF8",),
}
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
    # cv2 受限白名单（v2.15 图像处理演示）：纯计算 API 放行，IO/GUI/相机/模型加载全禁。
    # imread/imwrite 可读写任意绝对路径（信息泄露 + 写盘洞）；imshow 需 GUI 会挂死 subprocess；
    # VideoCapture 开摄像头；dnn 属深度学习推理（未来 AI 功能走专用通道，不在 render 范围）。
    # 输入图片经 image_path 参数由服务端校验后注入变量 img，模型不得自行读盘。
    # 注意：imshow 是 matplotlib 展示图像的必需 API（plt.imshow），只禁 cv2.imshow——
    # 在 Call 分支做精确拦截（本集合不含 imshow）。
    "imread", "imwrite", "imencode", "imdecode",
    "waitKey", "destroyAllWindows", "destroyWindow", "namedWindow",
    "VideoCapture", "VideoWriter", "dnn",
}

def loop_back(ax, from_bbox, to_bbox, side="right", label="", color="#0f5132", lw=1.5, pad=0.55):
    """从 from_bbox 侧边中点沿图外缘连续绕行到 to_bbox 侧边中点的回路（三折线，v2.27）。

    bbox 为 (x, y, w, h)（left-bottom 语义）。side: right/left。
    通道 x = 两框体最外沿 ± pad，保证不压任何框；出口/入口均为框侧边中点，
    首两段实线 + 末段单箭头——按构造连续，不存在断崖/悬浮/多段拼接。
    """
    from matplotlib.patches import FancyArrowPatch

    fx, fy, fw, fh = from_bbox
    tx, ty, tw, th = to_bbox
    if side == "right":
        ch = max(fx + fw, tx + tw) + pad
        fe, te = fx + fw, tx + tw
        sgn = 1.0
    else:
        ch = min(fx, tx) - pad
        fe, te = fx, tx
        sgn = -1.0
    cy_f, cy_t = fy + fh / 2, ty + th / 2
    ax.plot([fe, ch], [cy_f, cy_f], color=color, lw=lw, zorder=1, solid_capstyle="round")
    ax.plot([ch, ch], [cy_f, cy_t], color=color, lw=lw, zorder=1, solid_capstyle="round")
    ax.add_patch(FancyArrowPatch((ch, cy_t), (te, cy_t), arrowstyle="-|>",
                                 mutation_scale=15, lw=lw, color=color, zorder=1))
    if label:
        # 标签沿通道竖排（旋转90°），贴垂直段外侧，不与框/线重叠
        ax.text(ch + sgn * 0.3, (cy_f + cy_t) / 2, label, fontsize=9, color=color,
                ha="center", va="center", rotation=90)
    return True


# 分层架构图原语源码（v2.30）：几何由本函数算，调用者不手填坐标
def layer_stack(ax, layers, width_pt=760.0, title_fs=13.5, body_fs=10.5,
                arrow_labels=None, arrow_color="#333333", x_pad_pt=None,
                fit_shrink=True):
    """纵向分层架构图原语（v2.30）：标题独占顶部横带、正文逐行独占下方节距，按构造不重叠。

    layers：每层一项，写成 (标题, [正文行...], 面色, 边色)；面色/边色可省（浅灰+深灰）。
    arrow_labels：可选，第 i 项画在第 i 层与第 i+1 层之间的空隙里（空隙由本函数算出，
      所以箭头也不会压框）。
    返回：自上而下每层的框体 bbox 列表 [(x, y, w, h), ...]（1 数据单位 = 1 点）。

    为什么必须有这个原语（2026-09-14 真实事故）：模型手算排版——标题写 y+H-0.4、
    正文 va="bottom" 锚在 y+0.28H 且 linespacing=2.2，正文整块向上长进标题带，
    实测 5 层标题 5/5 压住正文（垂直重叠 0.25-0.32 单位）。框高必须由「标题带 +
    行数 × 行距」算出来，不能手填。本函数把全部尺寸写成字号的固定倍数，并令
    1 数据单位 = 1 点（画布与坐标域同步设定），使间距与字号的关系精确、与画布无关。
    """
    from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

    items = []
    for it in layers:
        if hasattr(it, "get"):
            title = str(it.get("title", ""))
            rows = [str(r) for r in (it.get("rows") or it.get("lines") or [])]
            face = str(it.get("face") or it.get("facecolor") or "#f2f2f4")
            edge = str(it.get("edge") or it.get("edgecolor") or "#4a4a4a")
        else:
            seq = list(it)
            title = str(seq[0]) if seq else ""
            rows = [str(r) for r in (list(seq[1]) if len(seq) > 1 and seq[1] else [])]
            face = str(seq[2]) if len(seq) > 2 else "#f2f2f4"
            edge = str(seq[3]) if len(seq) > 3 else "#4a4a4a"
        items.append((title, rows, face, edge))
    n = len(items)
    if n == 0:
        return []

    row_pitch = body_fs * 2.0      # 每行正文独占的竖直节距（2 倍字高）
    title_band = title_fs * 2.1    # 标题独占的横带高度
    pad_y = body_fs * 0.95         # 框上下内边距
    gap = body_fs * 1.7            # 框与框之间的空隙
    if x_pad_pt is None:
        x_pad_pt = body_fs * 1.1

    heights = [pad_y * 2.0 + title_band + max(1, len(r)) * row_pitch
               for _, r, _, _ in items]
    total = sum(heights) + gap * (n - 1)
    h_pt = total + pad_y * 2.0

    fig = ax.figure
    fig.set_size_inches(width_pt / 72.0, h_pt / 72.0)
    ax.set_position([0.0, 0.0, 1.0, 1.0])
    ax.set_xlim(0.0, width_pt)
    ax.set_ylim(0.0, h_pt)
    ax.axis("off")

    x0 = x_pad_pt * 0.5
    width = width_pt - x_pad_pt
    cx = x0 + width / 2.0
    boxes = []
    made = []
    y = h_pt - pad_y
    for (title, rows, face, edge), h in zip(items, heights):
        y -= h
        ax.add_patch(FancyBboxPatch((x0, y), width, h,
                                    boxstyle="round,pad=0,rounding_size=14",
                                    lw=2.0, edgecolor=edge, facecolor=face, zorder=1))
        # 标题：落在「标题带」正中。带上沿由框高推出、下方紧邻正文顶，故不会相交。
        made.append(ax.text(cx, y + h - pad_y - title_band / 2.0, title,
                            ha="center", va="center", fontsize=title_fs,
                            fontweight="bold", color=edge, zorder=3))
        # 正文：逐行独立定位（不用多行块——多行块高度受 linespacing 影响、会向上溢出）
        base = y + pad_y
        for i, line in enumerate(rows):
            made.append(ax.text(x0 + x_pad_pt * 0.5, base + row_pitch * (len(rows) - i - 0.5), line,
                                ha="left", va="center", fontsize=body_fs,
                                color="#1a1a1a", zorder=3))
        boxes.append((x0, y, width, h))
        y -= gap

    if arrow_labels is not None:
        for i, label in enumerate(list(arrow_labels)[: max(0, n - 1)]):
            bottom = boxes[i][1]
            nxt_top = boxes[i + 1][1] + boxes[i + 1][3]
            ax.add_patch(FancyArrowPatch((cx, bottom), (cx, nxt_top), arrowstyle="-|>",
                                         mutation_scale=18.0, lw=2.2, color=arrow_color,
                                         shrinkA=0.0, shrinkB=0.0, zorder=2))
            if label:
                ax.text(cx + 14.0, (bottom + nxt_top) / 2.0, str(label), ha="left",
                        va="center", fontsize=body_fs * 0.95, color="#444444", zorder=3)

    if fit_shrink and made:
        # 一次性收缩：正文长过框内宽度的自动降字号（只减不增），免得文字顶出框外
        inner = width - x_pad_pt
        try:
            fig.canvas.draw()
            rend = fig.canvas.get_renderer()
            k = 72.0 / fig.dpi
            for artist in made:
                wide = artist.get_window_extent(renderer=rend).width * k
                if wide > inner:
                    artist.set_fontsize(max(6.0, artist.get_fontsize() * inner / wide * 0.98))
            fig.canvas.draw()
        except (AttributeError, RuntimeError, ValueError):
            pass
    return boxes


# 原语源码注入包装模板（单一事实来源：单测直接测本函数，注入的是同一份源码）
_LOOP_HELPER_SRC = inspect.getsource(loop_back)
_LAYER_HELPER_SRC = inspect.getsource(layer_stack)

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
# 回环原语（v2.27）：沿图外缘连续绕行，避免手算几何导致的断线/穿框/悬浮
{loop_helper}
# 分层架构图原语（v2.30）：标题带 / 行距由内容算出，避免手填坐标导致压字
{layer_helper}
import numpy as np
import pandas as pd
import math, random, cmath
try:
    import scipy
except ImportError:
    scipy = None
{img_preamble}{code}
if not plt.get_fignums():
    print("NO_FIGURE")
else:
    plt.savefig({out_path!r}, dpi=100, bbox_inches="tight")
"""

_IMG_PREAMBLE = """\
import cv2
img = cv2.imread({image_path!r})
if img is None:
    print("IMG_LOAD_FAILED")
"""


def _missing_plot_deps(required: tuple[str, ...] = _PLOT_REQUIRED) -> list[str]:
    """当前解释器里缺失的绘图依赖（子进程同解释器，故此处结果与执行期一致）。

    缺依赖时子进程只会回一句裸 ModuleNotFoundError，模型看到「绘图失败: No module
    named matplotlib」会去改绘图代码——方向全错、白烧几轮。故在起子进程前先自检。
    """
    import importlib.util

    missing = []
    for mod in required:
        try:
            if importlib.util.find_spec(mod) is None:
                missing.append(mod)
        except (ImportError, ValueError):  # 冗余签名/命名空间包异常一律当缺失
            missing.append(mod)
    return missing


# dunder 拦截文案（v2.28）：判定逻辑一字未改，只把「为什么被拒 + 应当怎么改」说清。
# 旧文案说成「不允许文件读写/网络/系统调用」，模型据此无从自查——真实事故：为绕开
# Line2D 的箭头参数去写 FancyArrowPatch 子类，撞在这道门上后放弃画图。
_DUNDER_HINT = (
    "（dunder 属性一律禁止：__class__/__globals__/__subclasses__ 等可绕过白名单拿到任意类；"
    "若需自定义图元，直接用 matplotlib 现成的类（FancyArrowPatch / Arc / Rectangle 等）并传参，"
    "不要写 class 定义，也不要调 super().__init__）"
)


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
            if isinstance(node.func, ast.Attribute):
                # cv2.imshow 精确拦截：GUI 窗口在无头 subprocess 里会挂死（plt.imshow 放行）
                if node.func.attr == "imshow" and isinstance(node.func.value, ast.Name) and node.func.value.id == "cv2":
                    return "禁止调用: cv2.imshow（GUI 窗口无法在绘图环境中显示，请用 plt.imshow 展示图像）"
                # dunder 拦截（v2.16 补漏）：__class__/__mro__/__subclasses__/__globals__ 等
                # 可逃逸出 ast 白名单拿任意类（如 subprocess.Popen）执行系统命令，全部禁止
                # v2.28：判定不变，**只改文案**——旧文案说成「不允许文件读写/网络/系统调用」，
                # 模型据此无从自查（真实事故：为绕开 Line2D 箭头参数去写子类，撞在此处后放弃绘图）。
                if node.func.attr.startswith("__") and node.func.attr.endswith("__"):
                    return f"禁止调用: .{node.func.attr}{_DUNDER_HINT}"
                if node.func.attr in _BLOCKED_ATTRS:
                    return f"禁止调用: .{node.func.attr}（渲染工具仅用于绘图）"
        elif isinstance(node, ast.Attribute):
            # dunder 拦截（v2.16 补漏）：切断 __class__.__mro__[1].__subclasses__() 逃逸链
            # v2.28：判定不变，只改文案（见上）
            if node.attr.startswith("__") and node.attr.endswith("__"):
                return f"禁止访问: .{node.attr}{_DUNDER_HINT}"
            if node.attr in _BLOCKED_ATTRS:
                return f"禁止访问: .{node.attr}（渲染工具仅用于绘图）"
        elif isinstance(node, ast.Name) and node.id in _BLOCKED_NAMES:
            return f"禁止访问: {node.id}"
    return None


def _run_plot_code(code: str, out_path: str, timeout: int, image_path: str | None = None) -> tuple[bool, str]:
    """subprocess 隔离执行绘图代码（临时目录 cwd + 超时 + 输出封顶），PNG 落在 out_path。

    image_path 提供时（服务端已校验的项目图片），注入 `img` 变量（cv2 加载的 BGR 数组）。
    """
    preamble = _IMG_PREAMBLE.format(image_path=image_path) if image_path else ""
    wrapped = _WRAPPER_TEMPLATE.format(
        img_preamble=preamble, code=code, out_path=out_path, loop_helper=_LOOP_HELPER_SRC,
        layer_helper=_LAYER_HELPER_SRC,
    )
    with tempfile.TemporaryDirectory(prefix="luna_plot_", ignore_cleanup_errors=True) as tmp:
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
            # 内存上限（审核 P2）：超时只防死循环，不防 numpy 瞬时大分配 OOM 宿主
            apply_process_memory_limit(proc, _MAX_RENDER_MEMORY)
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
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            proc.kill()
            proc.wait()
        # 统一收尾（v2.26 评审 P2-3）：join drain 线程 + 关闭流 + 释放 Job 句柄——
        # 否则已死进程的 cwd（临时目录）句柄滞留，TemporaryDirectory rmtree 报 WinError 32
        t_out.join(timeout=2)
        t_err.join(timeout=2)
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass
        release_process_handle(proc)
        if timed_out:
            return False, f"绘图执行超时（>{timeout}s）"
        stderr = "".join(err_buf).strip()
        if overflow.is_set():
            return False, "绘图代码输出超限，已终止"
        if proc.returncode != 0:
            tail = stderr.splitlines()[-1][:300] if stderr else f"退出码 {proc.returncode}"
            return False, f"绘图失败: {tail}"
        if "NO_FIGURE" in "".join(out_buf):
            return False, "代码未创建任何图形（请确保调用了 plt.plot/plt.bar/plt.scatter 等绘图函数）"
        if "IMG_LOAD_FAILED" in "".join(out_buf):
            return False, "输入图片加载失败（cv2 无法解码该文件）"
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


def _stage_image(image_path: str, project_root: str | None, generated_dir: str) -> tuple[str, str]:
    """把项目图片校验后复制进产物目录，供聊天展示（v2.15 图像展示通用管道）。

    安全链：path_scope 越界校验（realpath 展开）→ 扩展名白名单 → 大小 ≤5MB
    → 魔数嗅探（防把任意文件当图片外发）。返回 (错误文案, 产物文件名)。
    未来 AI 视觉功能（检测标注图/OCR 结果等）复用本函数，勿另起炉灶。
    """
    if not image_path:
        return "缺少 image_path", ""
    if project_root is None:
        return "render 未绑定项目根（project_root 缺失），无法读取项目图片", ""
    decision = validate_path_scope(image_path, roots=(os.path.abspath(project_root),), cwd=os.path.abspath(project_root))
    if not decision.allowed:
        return f"图片路径越出项目作用域: {decision.reason}", ""
    src = decision.resolved or os.path.abspath(os.path.join(project_root, image_path))
    if not os.path.isfile(src):
        return f"图片文件不存在: {image_path}", ""
    ext = os.path.splitext(src)[1].lower()
    if ext not in _IMAGE_EXTS:
        return f"不支持的图片格式: {ext or '(无扩展名)'}（仅允许 {', '.join(sorted(_IMAGE_EXTS))}）", ""
    size = os.path.getsize(src)
    if size > MAX_INPUT_IMAGE_BYTES:
        return "输入图片过大（>5MB）", ""
    if size == 0:
        return "输入图片为空文件", ""
    with open(src, "rb") as f:
        head = f.read(16)
    if not any(head.startswith(magic) for magic in _IMAGE_MAGIC.get(ext, ())):
        return f"文件头与扩展名 {ext} 不符（魔数嗅探拒绝）", ""
    fname = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}{ext}"
    shutil.copyfile(src, os.path.join(generated_dir, fname))
    return "", fname


def render_handler(
    args: dict[str, Any],
    generated_dir: str | None = None,
    project_root: str | None = None,
    max_code_chars: int | None = None,
) -> str:
    """render 工具 handler：执行 matplotlib 绘图代码，返回图像的 markdown 引用。

    v2.15 扩展：image_path 提供时服务端校验项目图片并注入变量 img（cv2 BGR 数组）；
    code 留空且 image_path 提供时 = 直接展示该图片（展示其他工具生成的图像产物）。
    max_code_chars（v2.27）：绘图代码上限，配置 render.max_code_chars（默认 4000）。
    """
    limit = max_code_chars or MAX_CODE_CHARS
    code = str(args.get("code", "")).strip()
    image_path = str(args.get("image_path", "") or "").strip()

    if generated_dir is None:
        generated_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "generated"
        )
    os.makedirs(generated_dir, exist_ok=True)
    # 绝对化（v2.30）：绘图在子进程里跑、cwd 是临时目录，相对路径会写不出去，
    # 而且只回一句没头没尾的 FileNotFoundError（本仓库的老规矩：报错必须可自查）。
    generated_dir = os.path.abspath(generated_dir)
    _cleanup_generated(generated_dir)

    staged: str | None = None
    image_note = ""
    if image_path:
        err, staged = _stage_image(image_path, project_root, generated_dir)
        if err:
            if not code:
                return (
                    f"[render] 图片读取失败: {err}\n"
                    "[指令] 向学生说明原因：仅能读取教学项目内的图片文件。"
                )
            # 降级（v2.28）：图读不到不该连累绘图。模型常顺手填一个不存在的 image_path，
            # 旧行为会把同一份**完全有效**的 code 一起丢掉——真实事故：2026-09-01
            # 阿尔忒弥斯连续 3 次画「光的折射示意图」全废，产物目录一张图都没有。
            staged = None
            image_note = (
                "\n[render] 注意：image_path 读取失败（" + err + "），本次未注入 img 变量"
                "——代码里不要引用 img。"
            )

    if not code:
        if staged:
            return f"[render] 已展示图片：\n![{staged}](/data/generated/{staged})"
        return "参数错误: 缺少 code（或提供 image_path 直接展示图片）"
    if len(code) > limit:
        return f"代码过长（> {limit} 字符，已拒绝）。请精简代码后重试。"
    try:
        timeout = int(args.get("timeout", DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    timeout = max(1, min(timeout, 20))

    err = _validate_plot_code(code)
    if err:
        return (
            f"[render] 代码未通过安全校验: {err}\n"
            "[指令] 向学生解释原因：绘图工具只接受纯绘图代码（matplotlib/numpy/cv2 计算 API 等），"
            "不允许文件读写、网络与系统调用。请改写代码后重试。"
        )

    missing = _missing_plot_deps()
    if missing:
        return (
            f"[render] 绘图环境缺依赖: {', '.join(missing)}——当前服务的解释器里没有装。\n"
            "[指令] 这是环境问题、不是代码问题：如实告诉学生「绘图组件未安装」，"
            "并提醒核对启动服务用的解释器（需 matplotlib/numpy/pandas；本项目可用 "
            "`pip install -e \".[rag]\"` 补装）。不要反复改绘图代码重试。"
            + image_note
        )

    fname = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}.png"
    out_path = os.path.join(generated_dir, fname)
    ok, message = _run_plot_code(code, out_path, timeout, image_path=staged and os.path.join(generated_dir, staged))
    if not ok:
        return (
            f"[render] {message}\n"
            "[指令] 结合错误信息讲解原因，引导学生修正绘图代码后重试。"
            + image_note
        )
    # 落一份源码在产物旁（v2.30）：两次绘图事故（2026-09-01 折射图全废、
    # 2026-09-14 分层图标题压字）都拿不到当时的代码——会话是滚动 autosave、
    # 日志只记 edit/run/memory_save。有代码才能回放，才能改而不是重画。
    try:
        with open(os.path.splitext(out_path)[0] + ".py", "w", encoding="utf-8") as f:
            f.write(code)
    except OSError:
        pass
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
    return f"[render] 已生成图像：\n![{fname}](/data/generated/{fname})" + image_note
