"""路径作用域验证单元测试 — core/path_scope.py 与 core/tools.py 集成。"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.path_scope import (  # noqa: E402
    PathScopeDecision,
    extract_path_candidates,
    validate_command_paths,
    validate_path_scope,
)


def _roots(tmp_path) -> tuple[str, ...]:
    root = tmp_path / "workspace"
    root.mkdir()
    return (str(root),)


class TestExtractPathCandidates:
    def test_plain_command_no_path(self):
        assert extract_path_candidates("dir") == ()
        assert extract_path_candidates("git status") == ()

    def test_python_c_flag_excluded(self):
        assert extract_path_candidates('python -c "print(1)"') == ()

    def test_relative_path_extracted(self):
        cands = extract_path_candidates("dir ./sub")
        assert "./sub" in cands

    def test_absolute_windows_path_extracted(self):
        cands = extract_path_candidates("dir C:\\Windows\\System32")
        assert cands and cands[0].startswith("C:\\")

    def test_redirection_target_extracted(self):
        cands = extract_path_candidates("dir > ..\\outside.txt")
        assert any("outside.txt" in c for c in cands)

    def test_env_assignment_excluded(self):
        assert extract_path_candidates("FOO=bar dir") == ()

    def test_windows_slash_flags_excluded(self):
        cands = extract_path_candidates('findstr /s /i "def make_tools" core\\tools.py')
        assert "/s" not in cands
        assert "/i" not in cands
        assert "core\\tools.py" in cands


class TestValidatePathScope:
    def test_inside_root_allowed(self, tmp_path):
        root = _roots(tmp_path)[0]
        with open(os.path.join(root, "a.txt"), "w", encoding="utf-8") as f:
            f.write("x")
        d = validate_path_scope("a.txt", (root,))
        assert d.allowed

    def test_absolute_inside_root_allowed(self, tmp_path):
        root = _roots(tmp_path)[0]
        d = validate_path_scope(os.path.join(root, "a.txt"), (root,))
        assert d.allowed

    def test_absolute_outside_denied(self, tmp_path):
        root = _roots(tmp_path)[0]
        outside = os.path.join(tmp_path, "outside.txt")
        d = validate_path_scope(outside, (root,))
        assert not d.allowed
        assert "越出" in d.reason

    def test_parent_traversal_denied(self, tmp_path):
        root = _roots(tmp_path)[0]
        d = validate_path_scope("../outside.txt", (root,))
        assert not d.allowed

    def test_none_noop(self, tmp_path):
        d = validate_path_scope(None, _roots(tmp_path))
        assert d.allowed

    def test_cwd_relative_resolution(self, tmp_path):
        root = _roots(tmp_path)[0]
        d = validate_path_scope("../../outside.txt", (root,), cwd=os.path.join(root, "sub2"))
        assert not d.allowed  # 从 sub2 上跳两级，越出 root

    def test_glob_unmatched_validates_stable_prefix(self, tmp_path):
        root = _roots(tmp_path)[0]
        d = validate_path_scope("*.py", (root,))
        assert d.allowed  # 稳定前缀是根自身

    def test_glob_unmatched_outside_denied(self, tmp_path):
        root = _roots(tmp_path)[0]
        outside = os.path.join(tmp_path, "other", "*.py")
        d = validate_path_scope(outside, (root,))
        assert not d.allowed

    def test_relative_glob_unmatched_outside_denied(self, tmp_path):
        root = _roots(tmp_path)[0]
        d = validate_path_scope("..\\other\\*.py", (root,))
        assert not d.allowed

    def test_windows_path_inside_denied_on_posix_root(self, tmp_path):
        # 非 Windows 根（临时目录可能是 Windows，用 C:\\ 硬编码根）
        root = "C:\\FakeRoot"
        d = validate_path_scope("C:\\FakeRoot\\x.txt", (root,))
        assert d.allowed

    def test_windows_path_outside_denied(self, tmp_path):
        root = "C:\\FakeRoot"
        d = validate_path_scope("D:\\Other\\x.txt", (root,))
        assert not d.allowed


class TestValidateCommandPaths:
    def test_whitelist_command_ok(self, tmp_path):
        root = _roots(tmp_path)[0]
        d = validate_command_paths("git status", (root,))
        assert d.allowed

    def test_command_with_outside_path_denied(self, tmp_path):
        root = _roots(tmp_path)[0]
        d = validate_command_paths("dir ..\\outside.txt", (root,))
        assert not d.allowed

    def test_command_with_inside_path_allowed(self, tmp_path):
        root = _roots(tmp_path)[0]
        d = validate_command_paths("dir subdir", (root,))
        assert d.allowed

    def test_empty_command_allowed(self, tmp_path):
        d = validate_command_paths("", _roots(tmp_path))
        assert d.allowed


class TestToolsIntegration:
    """core/tools.py 的 _resolve_path 与 run 工具路径拦截。"""

    def test_resolve_path_traversal_rejected(self, tmp_path):
        from core.tools import _resolve_path

        root = str(tmp_path / "workspace")
        os.makedirs(root, exist_ok=True)
        with pytest.raises(ValueError):
            _resolve_path(root, "../outside.txt")

    def test_resolve_path_symlink_escape_rejected(self, tmp_path):
        from core.tools import _resolve_path

        root = tmp_path / "workspace"
        root.mkdir()
        outside = tmp_path / "secret.txt"
        outside.write_text("secret", encoding="utf-8")
        link = root / "link.txt"
        try:
            os.symlink(outside, link)
        except (OSError, NotImplementedError):
            pytest.skip("symlink 不可用（Windows 权限不足）")
        with pytest.raises(ValueError):
            _resolve_path(str(root), "link.txt")

    def test_run_rejects_outside_path(self, tmp_path):
        from core.tools import make_tools

        root = tmp_path / "workspace"
        root.mkdir()
        tools = {t.name: t for t in make_tools(str(root))}
        out = tools["run"].handler({"command": "dir ..\\outside.txt", "timeout": 5})
        assert "路径越出工作区" in out

    def test_run_allows_inside_path(self, tmp_path):
        from core.tools import make_tools

        root = tmp_path / "workspace"
        root.mkdir()
        (root / "sub").mkdir()
        tools = {t.name: t for t in make_tools(str(root))}
        out = tools["run"].handler({"command": "dir sub", "timeout": 5})
        assert "路径越出" not in out
