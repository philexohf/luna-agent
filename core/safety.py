"""命令执行安全层 — 白名单 + 超时 + 工作目录锁定。

run 工具只允许白名单内的只读命令，避免智能体误写项目文件或执行危险操作。
设计取舍：宁可拒绝一次合理请求，也不放行一条危险命令。
"""

import shlex
import subprocess
from dataclasses import dataclass

# 只读命令前缀白名单。每条要求"该命令默认只读"，否则不加入。
# 前缀匹配：命令以白名单项开头即通过（支持带参数的前缀）。
READONLY_PREFIXES = (
    "git log",
    "git status",
    "git diff",
    "git show",
    "git branch",
    "git remote",
    "git tag",
    "pytest --collect-only",
    "python --version",
    "pip show",
    "where",
    "dir",
)

# 完整命令白名单（精确匹配整条命令，统一小写存储，允许带参数）。
ALLOWED_EXACT = {
    "python -c",
    "python -v",
    "pwd",
    "cls",
    "type",
    "findstr",
}

# 明确禁止的危险命令片段。
DENY_FRAGMENTS = (
    "rm -rf",
    "del /s",
    "format",
    "shutdown",
    "taskkill",
    ">",
    ">>",
    "|",
    "&&",
    "||",
    "&",
)


@dataclass
class RunResult:
    ok: bool
    output: str
    error: str = ""


def _cmd_tokens(cmd: str) -> list[str]:
    try:
        return shlex.split(cmd, posix=False)
    except ValueError:
        return cmd.split()


class SafetyPolicy:
    """命令安全策略 — 白名单/黑名单可从 YAML 配置注入。"""

    def __init__(
        self,
        readonly_prefixes: tuple[str, ...] = READONLY_PREFIXES,
        allowed_exact: set[str] | None = None,
        deny_fragments: tuple[str, ...] = DENY_FRAGMENTS,
    ):
        self.readonly_prefixes = readonly_prefixes
        self.allowed_exact = set(allowed_exact) if allowed_exact is not None else set(ALLOWED_EXACT)
        self.deny_fragments = deny_fragments

    @classmethod
    def from_config(cls, cfg) -> "SafetyPolicy":
        perm = cfg.get("permissions").to_dict() if hasattr(cfg, "get") else {}
        return cls(
            readonly_prefixes=tuple(perm.get("readonly_prefixes", READONLY_PREFIXES)),
            allowed_exact=set(perm.get("allowed_exact", ALLOWED_EXACT)),
            deny_fragments=tuple(perm.get("deny_fragments", DENY_FRAGMENTS)),
        )

    def check_command(self, cmd: str) -> str | None:
        """返回 None 表示通过；否则返回拒绝原因。

        兼容旧语义：ask（可审批）在此仍视为拒绝——底层执行绝不绕行，
        审批放行由上层（run 工具）显式 approved 参数负责。
        """
        verdict = self.classify_command(cmd)
        if verdict == "allow":
            return None
        if verdict == "deny":
            return f"命令包含被禁止的片段: {self._deny_frag(cmd)}"
        return self._ask_reason(cmd)

    def classify_command(self, cmd: str) -> str:
        """三态判定：allow（白名单内）/ deny（危险片段，不可审批）/ ask（其余，可审批）。"""
        if not cmd.strip():
            return "deny"
        lowered = cmd.strip().lower()
        for frag in self.deny_fragments:
            if frag in lowered:
                return "deny"
        if any(lowered.startswith(p) for p in self.readonly_prefixes):
            return "allow"
        tokens = _cmd_tokens(lowered)
        first = tokens[0] if tokens else ""
        joined2 = " ".join(tokens[:2]) if len(tokens) >= 2 else ""
        if first in self.allowed_exact or joined2 in self.allowed_exact:
            return "allow"
        return "ask"

    def _deny_frag(self, cmd: str) -> str:
        lowered = cmd.strip().lower()
        for frag in self.deny_fragments:
            if frag in lowered:
                return frag
        return "?"

    def _ask_reason(self, cmd: str) -> str:
        return (
            f"命令不在白名单中（只读前缀: {self.readonly_prefixes[0]}…；"
            f"精确命令: {' / '.join(sorted(self.allowed_exact)) or '无'}）——可在执行阶段弹窗审批放行"
        )


def check_command(cmd: str) -> str | None:
    """兼容默认策略的便捷函数。"""
    return SafetyPolicy().check_command(cmd)


def run_command(cmd: str, cwd: str, timeout: int = 10, policy: SafetyPolicy | None = None, approved: bool = False) -> RunResult:
    policy = policy or SafetyPolicy()
    if not approved:
        reason = policy.check_command(cmd)
        if reason:
            return RunResult(ok=False, output="", error=f"安全拒绝: {reason}")
    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        return RunResult(ok=proc.returncode == 0, output=output.strip())
    except subprocess.TimeoutExpired:
        return RunResult(ok=False, output="", error=f"命令超时（{timeout}s）")
    except FileNotFoundError:
        return RunResult(ok=False, output="", error=f"命令不存在: {cmd}")
    except Exception as e:  # noqa: BLE001 - 统一兜底
        return RunResult(ok=False, output="", error=f"执行出错: {e}")
