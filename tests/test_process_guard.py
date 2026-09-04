"""子进程内存防护测试 — Windows Job Object 超限终止（审核 P2）。

非 Windows 平台为 no-op，跳过实际限制断言。
"""

import subprocess
import sys
import time

import pytest

from luna_agent.engine.process_guard import (
    apply_process_memory_limit,
    release_process_handle,
    terminate_job_tree,
)


def _spawn(code: str, limit_mb: int | None) -> subprocess.Popen:
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if limit_mb is not None:
        apply_process_memory_limit(proc, limit_mb * 1024 * 1024)
    return proc


@pytest.mark.skipif(sys.platform != "win32", reason="Job Object 仅 Windows")
def test_over_limit_process_terminated():
    """限制 128MB，子进程分配 512MB → 被 OS 终止（非正常退出）。

    限制余量须明显高于 python 冷启动提交量（~30-60MB），否则在启动开销偏高
    的机器上会误杀自身而 flaky。
    """
    proc = _spawn("x = bytearray(512 * 1024 * 1024)\nprint('ok')", limit_mb=128)
    proc.wait(timeout=60)
    assert proc.returncode != 0


@pytest.mark.skipif(sys.platform != "win32", reason="Job Object 仅 Windows")
def test_normal_process_unaffected():
    """正常低内存子进程不受影响（防护不误伤）。"""
    proc = _spawn("print('hello')", limit_mb=128)
    out, _ = proc.communicate(timeout=30)
    assert proc.returncode == 0
    assert "hello" in out


def test_non_windows_noop():
    """非 Windows 平台 no-op：不抛异常。"""
    if sys.platform == "win32":
        pytest.skip("本平台为 Windows，no-op 分支不可达")
    proc = _spawn("print('x')", limit_mb=128)
    out, _ = proc.communicate(timeout=30)
    assert proc.returncode == 0


def _open_pid_handle(pid: int) -> int:
    """按 pid 打开进程句柄（SYNCHRONIZE 用于等待终止）；打开失败返回 0。

    注意：不用按 pid 重新 OpenProcess 的方式轮询存活——进程死亡后 pid 可能被
    快速回收复用，产生「已死被判活」误报；应复用本句柄做 WaitForSingleObject。
    """
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    SYNCHRONIZE = 0x00100000
    return kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)


def _handle_signaled(handle: int) -> bool:
    """进程句柄是否已到终止态（WAIT_OBJECT_0）。"""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    return kernel32.WaitForSingleObject(handle, 0) == 0


def _close_handle(handle: int) -> None:
    import ctypes

    ctypes.WinDLL("kernel32").CloseHandle(handle)


@pytest.mark.skipif(sys.platform != "win32", reason="Job Object 仅 Windows")
def test_terminate_job_tree_kills_grandchildren():
    """terminate_job_tree 应终止孙进程（直接子进程已自然退出、孙进程仍存活的场景）。"""
    code = (
        "import subprocess, sys, time\n"
        # 孙进程必须与管道隔离（DEVNULL）：否则它握住父进程的 stdout 管道
        # （继承自 pytest），父进程退出后 EOF 永不达，communicate 会超时
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],\n"
        "                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,\n"
        "                     stderr=subprocess.DEVNULL)\n"
        "print(p.pid, flush=True)\n"
        "time.sleep(5)\n"
    )
    proc = _spawn(code, limit_mb=128)
    out, _ = proc.communicate(timeout=30)
    grandchild = int(out.strip().splitlines()[0])
    assert proc.returncode == 0  # 父进程自然退出（孙进程成为 Job 内孤儿）
    # 稳定句柄 pin 住进程对象：防 pid 复用导致「已死被判活」的误报窗口
    ghandle = _open_pid_handle(grandchild)
    assert ghandle  # 前置条件：孤儿孙进程确实还活着（打不开=已退出）
    terminate_job_tree(proc)
    deadline = time.monotonic() + 5
    while not _handle_signaled(ghandle) and time.monotonic() < deadline:
        time.sleep(0.1)
    signaled = _handle_signaled(ghandle)
    _close_handle(ghandle)
    assert signaled  # 整树终止已生效（句柄 pin 进程对象，无 pid 复用误报）
    release_process_handle(proc)  # 收尾：进程均已亡，Job 随句柄归零被内核清理
