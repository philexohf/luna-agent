"""run 子进程内存防护测试 — v2.29：run_command 可选挂 Windows Job 内存上限。

覆盖：
- run_command 层：memory_limit_mb 挂 Job（MB→字节换算）；0/None 不挂；超时路径释放句柄；
  真实超限被 OS 终止（Windows）。
- 工厂透传：make_engine_tools / teaching make_tools 把 run_memory_mb 传入 run_command；
  默认 0 = 不启用（None）。
- 配置默认值：DEFAULT_CONFIG.permissions.run_memory_mb 与 agent 读取默认一致。
"""

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luna_agent.engine.safety import run_command  # noqa: E402
from luna_agent.engine.tools import make_engine_tools  # noqa: E402

_OK_CODE = "print('guard-ok')"


def _spy_run_command(monkeypatch):
    """替换 engine.tools.run_command，捕获 memory_limit_mb 透传值。"""
    captured = {}

    def fake_run_command(cmd, cwd, timeout=10, policy=None, approved=False, memory_limit_mb=None):
        captured["memory_limit_mb"] = memory_limit_mb
        return SimpleNamespace(ok=True, output="ok", error="")

    monkeypatch.setattr("luna_agent.engine.tools.run_command", fake_run_command)
    return captured


class TestRunCommandLimit:
    """run_command 层：内存上限挂载行为。"""

    def test_limit_attaches_job_with_bytes(self, tmp_path, monkeypatch):
        """memory_limit_mb 非空：挂 Job 且 MB→字节换算正确，命令照常执行。"""
        calls = []

        def fake_apply(proc, limit_bytes):
            calls.append((proc, limit_bytes))

        monkeypatch.setattr("luna_agent.engine.safety.apply_process_memory_limit", fake_apply)
        result = run_command(
            [sys.executable, "-c", _OK_CODE], cwd=str(tmp_path),
            timeout=30, approved=True, memory_limit_mb=512,
        )
        assert result.ok and "guard-ok" in result.output
        assert len(calls) == 1
        assert calls[0][1] == 512 * 1024 * 1024

    def test_zero_limit_skips_job(self, tmp_path, monkeypatch):
        """0 / None：不挂 Job（默认关闭路径）。"""
        calls = []
        monkeypatch.setattr("luna_agent.engine.safety.apply_process_memory_limit",
                            lambda proc, b: calls.append(1))
        result = run_command([sys.executable, "-c", _OK_CODE], cwd=str(tmp_path), timeout=30,
                             approved=True, memory_limit_mb=0)
        assert result.ok
        assert calls == []

    def test_timeout_kills_tree_and_releases_handle(self, tmp_path, monkeypatch):
        """超时清理路径：整树终止（孙进程防孤儿）+ 释放 Job 句柄。"""
        released, terminated = [], []
        monkeypatch.setattr("luna_agent.engine.safety.release_process_handle",
                            lambda proc: released.append(proc))
        monkeypatch.setattr("luna_agent.engine.safety.terminate_job_tree",
                            lambda proc: terminated.append(proc))
        code = "import time; time.sleep(60)"
        result = run_command([sys.executable, "-c", code], cwd=str(tmp_path), timeout=2,
                             approved=True, memory_limit_mb=256)
        assert not result.ok and "超时" in result.error
        assert len(terminated) == 1  # 超时先整树终止，再释放句柄
        assert len(released) == 1

    @pytest.mark.skipif(sys.platform != "win32", reason="Job Object 仅 Windows")
    def test_over_limit_process_terminated(self, tmp_path):
        """限制 128MB、子进程分配 512MB → 被 OS 终止（绝不正常返回）。"""
        code = "x = bytearray(512 * 1024 * 1024)\nprint('done')"
        result = run_command([sys.executable, "-c", code], cwd=str(tmp_path), timeout=60,
                             approved=True, memory_limit_mb=128)
        assert not result.ok

    @pytest.mark.skipif(sys.platform != "win32", reason="Job Object 仅 Windows")
    def test_normal_process_unaffected(self, tmp_path):
        """限制内正常进程不受防护误伤。"""
        result = run_command([sys.executable, "-c", _OK_CODE], cwd=str(tmp_path), timeout=30,
                             approved=True, memory_limit_mb=128)
        assert result.ok and "guard-ok" in result.output


class TestFactoryForwarding:
    """工厂透传：run_memory_mb 参数一路送到 run_command。"""

    def test_engine_factory_forwards_limit(self, tmp_path, monkeypatch):
        captured = _spy_run_command(monkeypatch)
        tools = {t.name: t for t in make_engine_tools(str(tmp_path), run_memory_mb=768)}
        tools["run"].handler({"command": "python --version", "timeout": 5})
        assert captured["memory_limit_mb"] == 768

    def test_engine_factory_default_disabled(self, tmp_path, monkeypatch):
        captured = _spy_run_command(monkeypatch)
        tools = {t.name: t for t in make_engine_tools(str(tmp_path))}
        tools["run"].handler({"command": "python --version", "timeout": 5})
        assert captured["memory_limit_mb"] is None  # 默认 0 → None：不启用

    def test_teaching_factory_forwards_limit(self, tmp_path, monkeypatch):
        from luna_agent.teaching.tools import make_tools

        captured = _spy_run_command(monkeypatch)
        tools = {t.name: t for t in make_tools(str(tmp_path), run_memory_mb=1024)}
        tools["run"].handler({"command": "python --version", "timeout": 5})
        assert captured["memory_limit_mb"] == 1024


def test_default_config_matches_agent_fallback():
    """DEFAULT_CONFIG 默认值与 teaching/agent.py 读取兜底一致（1536MB）。"""
    from luna_agent.teaching.config import DEFAULT_CONFIG

    assert DEFAULT_CONFIG["permissions"]["run_memory_mb"] == 1536
