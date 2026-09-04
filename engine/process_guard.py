"""子进程资源防护 — Windows Job Object 内存上限（超限即被 OS 终止）。

通用引擎能力（领域无关）：渲染/代码执行等 subprocess 隔离场景共用，
防止 `numpy.zeros((10**9, 10**9))` 类瞬时大分配 OOM 宿主（timeout 只防死循环，
不防瞬时分配——审核 P2）。非 Windows 平台为 no-op（POSIX 后续可接
resource.setrlimit / 容器）。
"""

import os
from typing import Any

JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_INFO_CLASS_EXTENDED_LIMIT = 9


def apply_process_memory_limit(proc: Any, limit_bytes: int) -> None:
    """Windows 下把子进程挂入内存受限 Job；超限即终止。失败静默（不阻断执行）。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        class _BasicLimit(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class _ExtendedLimit(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimit),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return
        info = _ExtendedLimit()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_PROCESS_MEMORY
        info.ProcessMemoryLimit = limit_bytes
        if not kernel32.SetInformationJobObject(
            job, _JOB_INFO_CLASS_EXTENDED_LIMIT, ctypes.byref(info), ctypes.sizeof(info)
        ):
            kernel32.CloseHandle(job)
            return
        handle = getattr(proc, "_handle", None)
        if handle is None or not kernel32.AssignProcessToJobObject(job, handle):
            kernel32.CloseHandle(job)
            return
        # 持有句柄直至 proc 被回收（进程退出后 OS 自动清理）
        proc._memory_job = job
    except Exception:  # noqa: BLE001 - 防护失败不阻断执行
        return


def terminate_job_tree(proc: Any) -> None:
    """超时收尾：TerminateJobObject 终止 Job 内全部进程（含直接子进程派生出的孙进程）。

    只杀直接子进程（Popen.kill）会漏掉其派生的孙进程（multiprocessing 等）——
    它们失去父进程后仍无主存活并继续占内存。Job 句柄在 release_process_handle
    之前仍有效，可整树终止；未挂载 Job（限制关闭/非 Windows/Assign 失败）时为
    no-op，退回仅杀直接子进程的旧行为。
    """
    if os.name != "nt":
        return
    job = getattr(proc, "_memory_job", None)
    if not job:
        return
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.TerminateJobObject(job, 0)
    except Exception:  # noqa: BLE001 - 终止失败不阻断（Popen.kill 已兜底直接子进程）
        return


def release_process_handle(proc: Any) -> None:
    """主动释放挂载的 Job 句柄（v2.26 评审 P2-3）。

    进程已退出但 Job 句柄仍存活时，Job 对已死进程的引用会滞留其 cwd 目录句柄，
    导致 TemporaryDirectory 清理 rmtree 报 WinError 32（%TEMP% 泄漏）。调用方在
    kill/wait 后调用；非 Windows / 未挂载时 no-op。
    """
    if os.name != "nt":
        return
    job = getattr(proc, "_memory_job", None)
    if not job:
        return
    try:
        import ctypes
        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(job)
    except Exception:  # noqa: BLE001 - 释放失败不阻断
        return
    proc._memory_job = None
