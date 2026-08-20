"""子进程内存防护测试 — Windows Job Object 超限终止（审核 P2）。

非 Windows 平台为 no-op，跳过实际限制断言。
"""

import subprocess
import sys

import pytest

from luna_agent.engine.process_guard import apply_process_memory_limit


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
    """限制 64MB，子进程分配 256MB → 被 OS 终止（非正常退出）。"""
    proc = _spawn("x = bytearray(256 * 1024 * 1024)\nprint('ok')", limit_mb=64)
    proc.wait(timeout=60)
    assert proc.returncode != 0


@pytest.mark.skipif(sys.platform != "win32", reason="Job Object 仅 Windows")
def test_normal_process_unaffected():
    """正常低内存子进程不受影响（防护不误伤）。"""
    proc = _spawn("print('hello')", limit_mb=64)
    out, _ = proc.communicate(timeout=30)
    assert proc.returncode == 0
    assert "hello" in out


def test_non_windows_noop():
    """非 Windows 平台 no-op：不抛异常。"""
    if sys.platform == "win32":
        pytest.skip("本平台为 Windows，no-op 分支不可达")
    proc = _spawn("print('x')", limit_mb=64)
    out, _ = proc.communicate(timeout=30)
    assert proc.returncode == 0
