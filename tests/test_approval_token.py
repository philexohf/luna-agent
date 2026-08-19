"""审批令牌测试 — 批准一次后 ttl 内同类命令免确认（teaching/tools.py）。"""

import os
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luna_agent.teaching.tools import make_tools  # noqa: E402


@pytest.fixture()
def root(tmp_path):
    r = tmp_path / "workspace"
    r.mkdir()
    return str(r)


def _make(root, ttl=60, approve=True):
    confirm = Mock(return_value=True)
    tools = make_tools(
        root,
        approve_commands=approve,
        confirm=confirm,
        approve_token_ttl=ttl,
    )
    run = {t.name: t for t in tools}["run"]
    return run, confirm


class TestApprovalToken:
    def test_ask_requires_confirm_first_time(self, root):
        run, confirm = _make(root)
        out = run.handler({"command": "del 1.csv", "timeout": 5})
        assert "用户拒绝" not in out
        assert confirm.call_count == 1

    def test_python_c_requires_confirm(self, root):
        """BUG 修复回归：python -c 删除文件必须弹审批，不能走白名单静默执行。"""
        run, confirm = _make(root)
        out = run.handler({"command": 'python -c "import os; os.remove(r\'docs/x.pdf\')"', "timeout": 5})
        assert "用户拒绝" not in out
        assert confirm.call_count == 1

    def test_same_family_skips_confirm_after_approval(self, root):
        run, confirm = _make(root)
        run.handler({"command": "del 1.csv", "timeout": 5})
        run.handler({"command": "del 2.csv", "timeout": 5})
        assert confirm.call_count == 1  # 第二次同类直接放行

    def test_git_family_precise_to_subcommand(self, root):
        run, confirm = _make(root)
        run.handler({"command": "git commit -m x", "timeout": 5})
        run.handler({"command": "git reset --hard HEAD", "timeout": 5})  # 不同子命令族
        assert confirm.call_count == 2

    def test_git_same_subcommand_skips(self, root):
        run, confirm = _make(root)
        run.handler({"command": "git commit -m x", "timeout": 5})
        run.handler({"command": "git commit -m y", "timeout": 5})
        assert confirm.call_count == 1

    def test_different_family_asks_again(self, root):
        run, confirm = _make(root)
        run.handler({"command": "del 1.csv", "timeout": 5})
        run.handler({"command": "python train.py", "timeout": 5})
        assert confirm.call_count == 2

    def test_deny_never_approved(self, root):
        run, confirm = _make(root)
        out = run.handler({"command": "rm -rf data", "timeout": 5})
        assert "不可审批" in out
        assert confirm.call_count == 0

    def test_ttl_zero_disables_token(self, root):
        run, confirm = _make(root, ttl=0)
        run.handler({"command": "del 1.csv", "timeout": 5})
        run.handler({"command": "del 2.csv", "timeout": 5})
        assert confirm.call_count == 2  # ttl=0：每次逐条确认

    def test_denied_confirm_not_tokenized(self, root):
        confirm = Mock(return_value=False)
        tools = make_tools(root, approve_commands=True, confirm=confirm, approve_token_ttl=60)
        run = {t.name: t for t in tools}["run"]
        out = run.handler({"command": "del 1.csv", "timeout": 5})
        assert "用户拒绝了命令审批" in out
        out2 = run.handler({"command": "del 2.csv", "timeout": 5})
        assert "用户拒绝了命令审批" in out2
        assert confirm.call_count == 2  # 拒绝不授 token

    def test_approve_disabled_still_denies(self, root):
        run, confirm = _make(root, approve=False)
        out = run.handler({"command": "del 1.csv", "timeout": 5})
        assert "安全拒绝" in out
        assert confirm.call_count == 0

    def test_cache_cleanup_preserves_valid_tokens(self, root):
        """cache 超 32 条后写新 token 触发清理：有效 token 不被误删。"""
        run, confirm = _make(root, ttl=60)
        # 批准 40 个不同家族（ttl 未过期）
        for i in range(40):
            run.handler({"command": f"tool{i} --flag", "timeout": 5})
        assert confirm.call_count == 40
        # 再批准第 41 个（触发清理逻辑），此前 40 个家族的 token 应全部仍有效
        run.handler({"command": "tool40 --flag", "timeout": 5})
        run.handler({"command": "tool0 --flag", "timeout": 5})
        assert confirm.call_count == 41  # tool0 未再询问 → 有效 token 保留


class TestApprovalFamily:
    def test_family_keys(self):
        from luna_agent.teaching.tools import _approval_family

        assert _approval_family("del 1.csv") == "del"
        assert _approval_family("del old.txt") == "del"
        assert _approval_family("git commit -m x") == "git commit"
        assert _approval_family("git reset --hard") == "git reset"
        assert _approval_family("python train.py") == "python"
        assert _approval_family("") == ""
