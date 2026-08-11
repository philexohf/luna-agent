"""路径作用域验证 — 移植自 claw-code 的 WorkspacePathScope 思路。

目标：任何工具路径/命令路径候选都必须落在工作区根内，且比较基于规范化路径
（realpath 展开 symlink / `..` / 大小写），不能靠字符串前缀（可被 symlink 绕过）。

- extract_path_candidates：从 shell 命令文本里保守提取路径候选。
- validate_path_scope：单个路径的规范化校验（glob 未匹配时验证稳定前缀）。
- validate_command_paths：命令级入口，返回首个越界候选或 None。

与 claw-code 的差异：
- 支持 Windows（盘符/UNC），我们跑在 Windows 上，这是必须的。
- 多根支持：project_root 与受保护根可能不同（双根保护场景）。
- 函数式 API，保持 safety.py 一致的风格。
"""

import glob
import os
import re
import shlex
from dataclasses import dataclass

_GLOB_META = set("*?[")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_WINDOWS_UNC_RE = re.compile(r"^(?:\\\\|//)[^\\/]+[\\/][^\\/]+")
_ENV_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REDIRECTION_TARGET_RE = re.compile(r"^(?:\d*)?(?:<>|>>?|<)(.+)$|^&>>?(.+)$")


@dataclass(frozen=True)
class PathScopeDecision:
    allowed: bool
    reason: str
    candidate: str | None = None
    resolved: str | None = None


def extract_path_candidates(payload: str) -> tuple[str, ...]:
    """从命令文本中保守提取路径候选。

    规则（与 claw-code 一致）：shlex 分词（失败时退化为空白分词），跳过
    `-` 开头的 flag 与 `KEY=value` 赋值，剥离重定向操作符，展开 `~`/`$ENV`，
    仅保留"看起来像路径"的 token。
    """
    try:
        tokens = shlex.split(payload, posix=False)
    except ValueError:
        tokens = payload.split()
    raw_tokens = payload.split()
    candidates: list[str] = []
    for token in (*tokens, *raw_tokens):
        if not token or token.startswith("-") or _ENV_ASSIGNMENT_RE.match(token):
            continue
        if _is_flag(token):
            continue
        token = _strip_redirection_operator(token)
        expanded = os.path.expandvars(os.path.expanduser(token))
        if _looks_like_path(token) or _looks_like_path(expanded):
            candidate = expanded if _looks_like_path(expanded) else token
            if candidate not in candidates:
                candidates.append(candidate)
    return tuple(candidates)


def _is_flag(token: str) -> bool:
    """Windows `/x` 或 POSIX `-x` 形式的单段 flag（`/s` `/i` 等）。

    不排除盘符（C:\\）与多段绝对路径（/etc/passwd、docs/openworker）。
    """
    if token.startswith("-"):
        return not ("-" in token[1:] or "\\" in token[1:] or "/" in token[1:])
    if token.startswith("/"):
        rest = token[1:]
        return bool(rest) and "/" not in rest and "\\" not in rest and ":" not in rest
    return False


def _looks_like_path(token: str) -> bool:
    return (
        token in {".", ".."}
        or token.startswith(("./", "../", "/", "~/"))
        or ".." in token.split("/")
        or "/" in token
        or "\\" in token
        or any(char in token for char in _GLOB_META)
        or bool(_WINDOWS_DRIVE_RE.match(token) or _WINDOWS_UNC_RE.match(token))
    )


def _strip_redirection_operator(token: str) -> str:
    match = _REDIRECTION_TARGET_RE.match(token)
    if match is None:
        return token
    return next(group for group in match.groups() if group is not None)


def validate_path_scope(
    candidate: str | os.PathLike | None,
    roots: tuple[str, ...],
    cwd: str | None = None,
) -> PathScopeDecision:
    """规范化校验单个路径候选是否落在任一工作区根内。

    处理：`..`、`~`、`$ENV`、glob（未匹配时验证稳定前缀）、Windows 盘符/UNC、
    symlink（realpath 展开后再比较）。
    """
    if candidate is None:
        return PathScopeDecision(True, "无路径候选")
    raw = os.path.expandvars(os.path.expanduser(os.fspath(candidate)))
    if not raw:
        return PathScopeDecision(True, "空路径候选")
    if _is_windows_absolute(raw):
        return _validate_windows_path(raw, roots)
    base = os.path.abspath(cwd) if cwd else roots[0]
    path = os.path.join(base, raw) if not os.path.isabs(raw) else raw
    resolved_roots = tuple(os.path.realpath(r) for r in roots)
    for expanded_path in _expand_glob(path):
        resolved = os.path.realpath(expanded_path)
        if not any(_is_relative_to(resolved, root) for root in resolved_roots):
            return PathScopeDecision(
                False,
                "路径解析后越出工作区作用域",
                raw,
                resolved,
            )
    return PathScopeDecision(True, "路径位于工作区作用域内", raw, os.path.realpath(_expand_glob(path)[0]))


def validate_command_paths(
    cmd: str,
    roots: tuple[str, ...],
    cwd: str | None = None,
) -> PathScopeDecision:
    """命令级入口：提取所有路径候选并逐个校验，返回首个失败或整体通过。"""
    if not cmd.strip():
        return PathScopeDecision(True, "空命令")
    for candidate in extract_path_candidates(cmd):
        decision = validate_path_scope(candidate, roots, cwd)
        if not decision.allowed:
            return decision
    return PathScopeDecision(True, "命令引用的路径均位于工作区作用域内")


def _expand_glob(path: str) -> tuple[str, ...]:
    if not any(char in path for char in _GLOB_META):
        return (path,)
    matches = tuple(glob.glob(path, recursive=True))
    if matches:
        return matches
    # glob 无匹配：验证非 glob 的稳定前缀（父级必须仍在作用域内）
    cur = path
    while cur and any(char in os.path.basename(cur) for char in _GLOB_META):
        nxt = os.path.dirname(cur)
        if nxt == cur:
            break
        cur = nxt
    return (cur or path,)


def _validate_windows_path(raw: str, roots: tuple[str, ...]) -> PathScopeDecision:
    from ntpath import relpath

    candidate = os.path.expandvars(os.path.expanduser(raw))
    # 与普通分支一致：realpath 展开 symlink/junction 后再比较（junction 普通用户可建）
    resolved_candidate = os.path.realpath(candidate)
    for root in roots:
        root_text = str(root)
        if not _is_windows_absolute(root_text):
            continue
        resolved_root = os.path.realpath(root_text)
        try:
            rel = relpath(resolved_candidate, resolved_root)
        except ValueError:
            continue  # 不同盘符，无可比性
        if rel == "." or not rel.startswith(".."):
            return PathScopeDecision(True, "Windows 路径位于工作区作用域内", candidate, resolved_candidate)
    return PathScopeDecision(False, "Windows 绝对路径越出工作区作用域", candidate, resolved_candidate)


def _is_windows_absolute(value: str) -> bool:
    return bool(_WINDOWS_DRIVE_RE.match(value) or _WINDOWS_UNC_RE.match(value))


def _is_relative_to(path: str, root: str) -> bool:
    """规范化路径是否位于根内（relpath 越界时以 `..` 开头，等价于 relative_to）。"""
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        return False  # 不同盘符
    return rel == "." or not (rel == ".." or rel.startswith(".." + os.sep))
