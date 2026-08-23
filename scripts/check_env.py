#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
check_env.py — 深度学习训练环境体检工具

用途：一次运行，摸清与「跑训练」相关的环境配置，并对明显异常给出提示。
适用：排查 PyTorch / CUDA / GPU / 显存 / 关键依赖 相关的问题。

设计原则：
  1. 不因某个检查失败就崩——每项独立 try/except，全部跑完再出汇总。
  2. 不只列数字，还给出「正常 / 警告 / 危险」判定和一句话建议。
  3. torch 未安装时不报错，只提示去装，并继续检查其余项。

用法：
  python check_env.py            # 终端彩色输出
  python check_env.py --json     # 输出 JSON（供脚本/日志解析）
"""

import sys
import os
import json
import platform
import shutil
import subprocess

# Windows 控制台默认 GBK（cp936），特殊字符（如 ↳）会触发 UnicodeEncodeError。
# 强制 stdout 使用 UTF-8，非法字符做替换，保证任意终端都能跑（不崩、不乱码）。
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ---------- 小工具：彩色输出 ----------
class C:
    RESET = "\033[0m"
    RED = "\033[91m"
    YELLOW = "\033[93m"
    GREEN = "\033[92m"
    CYAN = "\033[96m"
    BOLD = "\033[1m"

def fmt(text, *codes):
    return "".join(codes) + text + C.RESET

VERDICT_ICON = {
    "OK":  fmt("PASS", C.GREEN),
    "WARN": fmt("WARN", C.YELLOW),
    "FAIL": fmt("FAIL", C.RED),
    "INFO": fmt("INFO", C.CYAN),
}

# 结果收集器：每项一个 dict，最后统一输出
results = []

def add_check(section, name, verdict, detail, advice=""):
    """挂一条检查结果。verdict: OK/WARN/FAIL/INFO"""
    results.append({
        "section": section,
        "name": name,
        "verdict": verdict,
        "detail": detail,
        "advice": advice,
    })

# ---------- 便捷探测函数 ----------
def run_cmd(cmd, timeout=10):
    """执行 shell 命令，返回 (returncode, stdout, stderr)。失败也不抛异常。"""
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            shell=(sys.platform == "win32"),
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as e:
        return -1, "", str(e)

def which(prog):
    return shutil.which(prog)

# ---------- 0. 基础信息 ----------
def check_basic():
    pyver = sys.version.split()[0]
    exe = sys.executable or "(unknown)"
    add_check("基本环境", "Python 版本", "OK" if int(pyver.split(".")[0]) >= 3 and int(pyver.split(".")[1]) >= 8 else "WARN",
              f"{pyver}  @ {exe}",
              "训练项目通常建议 Python 3.10+（本项目要求 3.10+）。")
    # 是否 Windows 商店占位 python（经典坑）
    if sys.platform == "win32" and "WindowsApps" in exe and "python.exe" in exe.lower():
        add_check("基本环境", "解释器来源", "FAIL",
                  "检测到 WindowsApps 占位 python（商店假 python）",
                  "请先 conda activate 你的环境，或用环境绝对路径 python（见 README）。")
    else:
        add_check("基本环境", "解释器来源", "OK", f"{sys.platform} / {platform.node()}", "")

    # 操作系统
    add_check("基本环境", "操作系统", "OK", f"{platform.system()} {platform.release()} ({platform.machine()})", "")

    # Conda 环境（若有）
    conda_env = os.environ.get("CONDA_DEFAULT_ENV", "")
    conda_prefix = os.environ.get("CONDA_PREFIX", "")
    if conda_env:
        add_check("基本环境", "Conda 环境", "OK", f"{conda_env}  @ {conda_prefix}", "")
    else:
        add_check("基本环境", "Conda 环境", "INFO", "未检测到激活的 conda 环境", "若依赖由 conda 管理，请先激活环境再运行本工具。")

# ---------- 1. 关键依赖 ----------
def check_deps():
    deps = [
        ("torch", "PyTorch"),
        ("numpy", "NumPy"),
        ("transformers", "Transformers"),
    ]
    for pkg, label in deps:
        try:
            mod = __import__(pkg)
            ver = getattr(mod, "__version__", "(unknown)")
            add_check("关键依赖", f"{label}", "OK", f"{ver}")
        except ImportError:
            need = "训练核心依赖" if label == "PyTorch" else "可选依赖"
            add_check("关键依赖", f"{label}", "WARN", "未安装",
                      f"{label} 为{need}，训练前请安装：pip install {pkg}")

# ---------- 2. torch / CUDA / GPU ----------
def check_torch_gpu():
    try:
        import torch
    except ImportError:
        add_check("GPU/训练", "torch", "FAIL", "未安装",
                  "训练环境必需 torch。安装：pip install torch>=2.0"
                  "（若要用 GPU，请装对应 CUDA 版，勿装默认 CPU 版）")
        add_check("GPU/训练", "CUDA 可用", "FAIL", "无法判断（torch 未装）", "装好 torch 后再运行本工具。")
        return

    # 版本
    add_check("GPU/训练", "PyTorch 版本", "OK", torch.__version__, "")

    # 编译时的 CUDA 版本（torch 本身带什么 CUDA runtime）
    cuda_build = torch.version.cuda
    if cuda_build:
        add_check("GPU/训练", "torch 编译 CUDA", "OK", f"CUDA {cuda_build}", "")
    else:
        add_check("GPU/训练", "torch 编译 CUDA", "WARN", "无（这是 CPU 版 torch）",
                  "当前 torch 为 CPU 版，无法调用 GPU。若需 GPU，请卸载后重装对应 CUDA 版。")

    # 运行时是否可用
    avail = torch.cuda.is_available()
    if avail:
        add_check("GPU/训练", "CUDA 可用", "OK", "True",
                  "GPU 路径可用，torch 能调用 CUDA。")
    else:
        add_check("GPU/训练", "CUDA 可用", "FAIL", "False",
                  "torch 检测不到可用 CUDA。排查顺序：①驱动是否装(nvidia-smi) ②是否 CPU 版 torch "
                  "③CUDA_VISIBLE_DEVICES 是否被限制 ④驱动与 torch CUDA 版本是否匹配。")

    # 驱动版本（nvidia-smi）
    if which("nvidia-smi"):
        rc, out, _ = run_cmd(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"])
        if rc == 0 and out.strip():
            add_check("GPU/训练", "NVIDIA 驱动", "OK", out.strip().replace("\n", " | "), "")
        else:
            add_check("GPU/训练", "NVIDIA 驱动", "WARN", "nvidia-smi 存在但无输出", "驱动可能异常。")
    else:
        add_check("GPU/训练", "NVIDIA 驱动(nvidia-smi)", "WARN", "未找到 nvidia-smi",
                  "系统可能无 NVIDIA 驱动，或不在 PATH。若机器有 N 卡请排查驱动安装。")

    # 设备列表 + 显存
    if avail:
        count = torch.cuda.device_count()
        add_check("GPU/训练", "GPU 设备数", "OK", f"{count}", "")
        for i in range(count):
            try:
                name = torch.cuda.get_device_name(i)
                total = torch.cuda.get_device_properties(i).total_memory / 1024**3
                used = torch.cuda.memory_allocated(i) / 1024**3
                free = total - used
                # 显存近乎用尽 -> 警告
                w = "WARN" if free < 0.5 else "OK"
                add_check("GPU/训练", f"GPU[{i}] {name}", w,
                          f"总显存 {total:.1f} GB | 已用 {used:.1f} GB | 空闲 {free:.1f} GB",
                          "空闲不足 0.5 GB，训练易 OOM，请释放占用或切小 batch。" if w == "WARN" else "")
            except Exception as e:
                add_check("GPU/训练", f"GPU[{i}]", "WARN", f"读取失败: {e}", "")
    else:
        add_check("GPU/训练", "GPU 设备", "INFO", "CUDA 不可用，不枚举设备", "")

# ---------- 3. 环境变量（影响 GPU 选择）----------
def check_env_vars():
    seen = os.environ.get("CUDA_VISIBLE_DEVICES", "")
    if seen:
        add_check("环境变量", "CUDA_VISIBLE_DEVICES", "WARN", f"被设置为『{seen}』",
                  "此项会限制 torch 只能看到指定 GPU。若未手动设置却出现了，检查配置文件/启动脚本。")
    else:
        add_check("环境变量", "CUDA_VISIBLE_DEVICES", "OK", "未设置（默认可见所有 GPU）", "")

# ---------- 4. 汇总 ----------
def print_report():
    print(fmt("\n===== 深度学习训练环境体检 =====", C.BOLD, C.CYAN))
    current_section = None
    bad = 0
    for r in results:
        if r["section"] != current_section:
            current_section = r["section"]
            print(fmt(f"\n[{current_section}]", C.BOLD))
        icon = VERDICT_ICON.get(r["verdict"], r["verdict"])
        print(f"  {icon}  {r['name']}: {r['detail']}")
        if r["advice"]:
            print(fmt(f"        -> {r['advice']}", C.YELLOW))
        if r["verdict"] == "FAIL":
            bad += 1
    print(fmt(f"\n===== 汇总：{len(results)} 项检查，{bad} 项问题 =====", C.BOLD,
              C.RED if bad else C.GREEN))
    if bad:
        print(fmt("建议按 FAIL/WARN 项逐条排查，大多可定位训练环境问题。", C.YELLOW))
    else:
        print(fmt("环境整体健康，可直接开始训练。", C.GREEN))

def output_json():
    print(json.dumps(results, ensure_ascii=False, indent=2))

# ---------- 入口 ----------
def main():
    check_basic()
    check_deps()
    check_torch_gpu()
    check_env_vars()

    if "--json" in sys.argv:
        output_json()
    else:
        print_report()

if __name__ == "__main__":
    main()
