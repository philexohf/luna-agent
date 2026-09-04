"""命令执行安全层 — 命令族分类 + token 级危险模式 + 工作目录锁定。

run 工具只允许白名单内的只读命令，避免智能体误写项目文件或执行危险操作。
设计取舍：宁可拒绝一次合理请求，也不放行一条危险命令。

v2.6 重构（命令分类验证，吸收 claw-code bash_validation 思路）：
- 字符串黑名单 → token 级危险模式（shlex 分词后连续子序列匹配）：
  误伤消除——`format` 不再拦 `git format-patch`；`echo "a>b"` 不再被 `>` 误伤。
- git 命令族：只读子命令表 allow / 写子命令 ask（execute 阶段可审批）。
- 写类命令表（del/move/copy/powershell 等）一律 ask。
"""

import locale
import shlex
import subprocess
from dataclasses import dataclass

from luna_agent.engine.process_guard import (
    apply_process_memory_limit,
    release_process_handle,
    terminate_job_tree,
)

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
)

# 完整命令白名单（精确匹配整条命令，统一小写存储，允许带参数）。
# 只收录默认只读的整条命令。python -c/-v 是任意代码执行通道
# （os.remove/shutil.rmtree/文件写都能干），曾绕过审批静默删文件（2026-08-14 事故），
# 已移出——一律走 ask 审批，绝不默认放行。
ALLOWED_EXACT = {
    "findstr",
}

# 明确禁止的危险命令片段（兼容配置项：每个片段分词后做连续 token 匹配）。
DENY_FRAGMENTS = (
    "rm -rf",
    "del /s",
    "format",
    "shutdown",
    "taskkill",
    # v2.26 L1（P1-3）：超宽单 token（> / >> / | / && / || / &）已移除——任何管道/重定向被
    # 全 deny 属误伤（拆 token 后各命令仍被独立判定，危险命令照拦）。
    # 混淆执行（curl X | bash 跨 token 形态）由 _classify_pipe_exec 独立判定（见下）；
    # eval $( 由 _classify_eval_subst 判定（shlex 会把 "$(curl" 粘连成单 token，连续匹配失效）；
    # 本表只保留可连续子序列匹配的项：
    "iex (",
    # Windows 原生破坏性（对齐 hermes approval.py 危险模式库）
    "reg delete", "cipher /w", "diskpart", "bcdedit /set",
    "vssadmin delete", "wbadmin delete",
)

# 管道喂解释器混淆执行（跨 token 匹配——"curl http://x | bash" 中 curl 与 | 不相邻）：
# 下载/解码工具经管道把不可信内容喂给解释器（hermes 危险模式库的 curl|bash 家族）
_PIPE_EXEC_DANGER_HEAD = (
    ("curl",), ("wget",), ("base64", "-d"), ("xxd", "-r"),
    ("iwr",), ("invoke-webrequest",), ("certutil", "-urlcache"),
)
_PIPE_EXEC_TARGETS = ("bash", "sh", "dash", "zsh", "python", "python3", "perl", "ruby", "iex", "powershell")


def _classify_pipe_exec(tokens: list[str]) -> bool:
    """检测「下载/解码工具 | 解释器」形态：管道前的 token 序列命中危险头部且管道后紧跟解释器。"""
    for i, t in enumerate(tokens):
        if t == "|" and i + 1 < len(tokens) and tokens[i + 1].lower() in _PIPE_EXEC_TARGETS:
            head = tokens[:i]
            if any(_is_token_subsequence(head, p) for p in _PIPE_EXEC_DANGER_HEAD):
                return True
    return False


# 复合命令分隔符（v2.27 评审 P2-1）：各段独立判定——破坏性后段不再被前缀匹配短路
_COMMAND_SEPARATORS = ("&&", "||", "&", ";", "|")


def _classify_eval_subst(tokens: list[str]) -> bool:
    """eval + 命令替换（$()）组合（shlex 会把「$(curl」粘连成单 token，连续匹配失效）。"""
    return bool(tokens) and tokens[0].lower() == "eval" and any(t.startswith("$(") for t in tokens)

# git 只读子命令：直接 allow。
GIT_READONLY_SUBCOMMANDS = {
    "status", "log", "diff", "show", "branch", "remote", "tag",
    "ls-files", "ls-tree", "rev-parse", "describe", "check-ignore",
    "help", "config", "shortlog", "blame", "annotate", "name-rev",
}

# git 写类子命令（不在只读表内即视为写类 → ask 可审批）。
# 特判：branch/tag 按后续 flag 区分读写；stash 仅 list/show 只读（裸 stash=push 是写）。

# 写类命令表：判 ask（execute 阶段可审批）。危险命令已被 DENY_FRAGMENTS 拦截。
WRITE_COMMANDS = {
    "del", "erase", "rmdir", "rd", "mkdir", "md", "move", "ren", "rename",
    "copy", "xcopy", "robocopy", "replace", "attrib", "icacls", "takeown",
    "echo", "set", "setx", "reg", "regedit", "mshta", "certutil",
    "curl", "wget", "powershell", "pwsh", "cmd", "start",
}

_GIT_BRANCH_WRITE_FLAGS = ("-d", "-D", "-m", "-M", "--delete", "--move")
_GIT_TAG_WRITE_FLAGS = ("-a", "-d", "-f", "-m", "--delete", "--annotate")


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


def _frag_to_pattern(frag: str) -> tuple[str, ...]:
    """配置片段 → token 模式（小写）。操作符（>、&& 等）也是单 token 模式。"""
    try:
        toks = shlex.split(frag, posix=False)
    except ValueError:
        toks = frag.split()
    return tuple(t.lower() for t in toks)


def _is_token_subsequence(tokens: list[str], pattern: tuple[str, ...]) -> bool:
    """pattern 是否为 tokens 的连续子序列（token 级精确匹配，非子串）。"""
    n = len(pattern)
    if n == 0:
        return False
    for i in range(len(tokens) - n + 1):
        if tuple(tokens[i:i + n]) == pattern:
            return True
    return False


def _git_subcommand(tokens: list[str]) -> str | None:
    """提取 git 子命令：跳过 `-c key=val` 与单个 flag。"""
    i = 1
    while i < len(tokens):
        t = tokens[i]
        if t in ("-c", "-C"):
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        return t
    return None


def _git_classify(tokens: list[str]) -> str:
    """git 命令族判定：只读子命令 allow / 写与未知 ask（可审批）。"""
    sub = _git_subcommand(tokens)
    if sub is None:
        return "allow"  # 裸 git / 仅 flag：无副作用
    rest = " ".join(tokens[2:])
    if sub == "branch" and any(f in rest for f in _GIT_BRANCH_WRITE_FLAGS):
        return "ask"
    if sub == "tag" and any(f in rest for f in _GIT_TAG_WRITE_FLAGS):
        return "ask"
    if sub == "stash":
        words = rest.split()
        # 裸 git stash 默认等于 push（写）；stash branch/create/-p 等也是写——仅 list/show 只读
        return "allow" if words and words[0] in ("list", "show") else "ask"
    if sub in GIT_READONLY_SUBCOMMANDS:
        return "allow"
    return "ask"  # commit/push/reset/checkout/... 或未知子命令


class SafetyPolicy:
    """命令安全策略 — 命令族分类 + token 级危险模式，白名单/黑名单可配置。"""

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
        """三态判定：allow（只读命令）/ deny（危险模式，不可审批）/ ask（其余，可审批）。

        判定顺序：
          1. 全串 token 级危险模式（deny_fragments / 管道喂解释器 / eval $()）→ deny
          2. 复合命令拆段（&&/||/&/;/|）逐段判定：任一段 ask → ask；全 allow → allow
          3. 单段：git 命令族 / 只读前缀白名单 / 精确白名单 → allow，其余 → ask
        """
        if not cmd.strip():
            return "deny"
        lowered = [t.lower() for t in _cmd_tokens(cmd.strip())]
        if not lowered:
            return "deny"
        # 1. token 级危险模式（deny_fragments 分词后连续子序列匹配）
        for frag in self.deny_fragments:
            if _is_token_subsequence(lowered, _frag_to_pattern(frag)):
                return "deny"
        # 1b. 管道喂解释器混淆执行（跨 token 形态，v2.26 L1）
        if _classify_pipe_exec(lowered):
            return "deny"
        # 1c. eval + $() 命令替换（shlex 粘连 token，v2.26 L1）
        if _classify_eval_subst(lowered):
            return "deny"
        # 2. 复合命令拆段聚合（v2.27 P2-1）
        segments = self._split_segments(lowered)
        if len(segments) > 1:
            if any(self._classify_single(seg) == "ask" for seg in segments):
                return "ask"
            return "allow"
        return self._classify_single(lowered)

    @staticmethod
    def _split_segments(lowered: list[str]) -> list[list[str]]:
        """按 &&/||/&/;/| 拆分命令段。

        分隔符为独立 token（前后有空格）时直接切段；`;` 粘连在 token 尾/头
        （`x;rm`）也拆——PowerShell/POSIX 语义无需空格。
        有意不拆粘连的 `&`/`&&`/`|`：会误伤 `2>&1` 这类重定向惯用形
        （当前 shell=False 下粘连形态不执行；若未来引入 shell=True 需重新评估）。
        """
        segs: list[list[str]] = []
        cur: list[str] = []
        for t in lowered:
            if t in _COMMAND_SEPARATORS:
                if cur:
                    segs.append(cur)
                    cur = []
                continue
            if ";" in t:
                parts = t.split(";")
                for i, part in enumerate(parts):
                    if i > 0 and cur:
                        segs.append(cur)
                        cur = []
                    if part:
                        cur.append(part)
                continue
            cur.append(t)
        if cur:
            segs.append(cur)
        return segs

    def _classify_single(self, lowered: list[str]) -> str:
        """单段命令判定（不含全串 deny 检查）：git 族 / 只读前缀 / 精确白名单 / ask。"""
        if not lowered:
            return "ask"
        # git 命令族
        if lowered[0] == "git":
            return _git_classify(lowered)
        # 只读前缀白名单（argv 级精确前缀：token 序列匹配，非字符串前缀——
        # 字符串前缀会误放行 "wherex" 命中 "where" 之类，2026-08-15 升级）
        for p in self.readonly_prefixes:
            pattern = _frag_to_pattern(p)
            if len(lowered) >= len(pattern) and tuple(lowered[:len(pattern)]) == pattern:
                return "allow"
        # 精确白名单
        first = lowered[0]
        joined2 = " ".join(lowered[:2]) if len(lowered) >= 2 else ""
        if first in self.allowed_exact or joined2 in self.allowed_exact:
            return "allow"
        # 其余（含写类命令）→ ask 可审批
        return "ask"

    def _deny_frag(self, cmd: str) -> str:
        lowered = [t.lower() for t in _cmd_tokens(cmd)]
        for frag in self.deny_fragments:
            if _is_token_subsequence(lowered, _frag_to_pattern(frag)):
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


def run_command(
    cmd: str | list[str],
    cwd: str,
    timeout: int = 10,
    policy: SafetyPolicy | None = None,
    approved: bool = False,
    memory_limit_mb: int | None = None,
) -> RunResult:
    """执行命令（无 shell）——可选挂子进程内存上限（v2.29，对齐 code.py/render.py P2 模式）。

    timeout 只防死循环，不防 `numpy.zeros((10**9, 10**9))` 类瞬时大分配 OOM 宿主；
    memory_limit_mb 非空时把进程挂入 Windows Job（超限即被 OS 终止）。非 Windows 平台
    process_guard 为 no-op，本参数自动失效（行为与旧实现一致）。
    """
    policy = policy or SafetyPolicy()
    if not approved:
        reason = policy.check_command(cmd if isinstance(cmd, str) else " ".join(cmd))
        if reason:
            return RunResult(ok=False, output="", error=f"安全拒绝: {reason}")
    try:
        proc = subprocess.Popen(
            cmd,
            shell=False,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            # v2.26 评审 P3：Windows 控制台输出多为 GBK——硬编码 utf-8 会输出 � 乱码；
            # 按系统首选编码兜底（utf-8 环境不变）
            encoding=locale.getpreferredencoding(False) or "utf-8",
            errors="replace",
        )
    except FileNotFoundError:
        return RunResult(ok=False, output="", error=f"命令不存在: {cmd}")
    except Exception as e:  # noqa: BLE001 - 统一兜底（cwd 无效/路径过长等），不冒泡到 agent
        return RunResult(ok=False, output="", error=f"执行出错: {e}")
    # 内存上限：进程启动到 Assign 间存在极短竞态（assign 前已超限则静默不限制），
    # 且宿主已被外部 Job 包裹（某些启动器环境）时 Assign 同样静默失败——两情形均
    # 降级为不限制，可接受：不为此引入 CREATE_SUSPENDED + ResumeThread 的复杂度。
    if memory_limit_mb:
        apply_process_memory_limit(proc, memory_limit_mb * 1024 * 1024)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001 - 进程已自然退出时 kill 可忽略
            pass
        # 整树终止（含 multiprocessing 等孙进程）：防 kill 只杀直接子进程后的孤儿
        # 继续占内存；未挂 Job（非 Windows/限制关闭/Assign 失败）时 no-op 退回旧行为
        terminate_job_tree(proc)
        try:
            proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001 - 清管道防死锁
            pass
        release_process_handle(proc)
        return RunResult(ok=False, output="", error=f"命令超时（{timeout}s）")
    except Exception as e:  # noqa: BLE001 - 统一兜底（communicate 侧异常）
        release_process_handle(proc)
        return RunResult(ok=False, output="", error=f"执行出错: {e}")
    release_process_handle(proc)
    output = (out or "") + (err or "")
    return RunResult(ok=proc.returncode == 0, output=output.strip())
