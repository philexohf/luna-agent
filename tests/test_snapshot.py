"""快照回滚测试 — engine/snapshot.py（备份/检查点/回滚/双根）。"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from luna_agent.engine.snapshot import SnapshotManager  # noqa: E402


@pytest.fixture()
def proj(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "main.py").write_text("v1", encoding="utf-8")
    return root


class TestSnapshotManager:
    def test_backup_before_edit(self, proj):
        m = SnapshotManager(str(proj), snapshot_dir="snapshots")
        path = str(proj / "main.py")
        assert m.backup_before_edit(path) is True
        assert m.backup_before_edit(path) is False  # 首次备份不覆盖
        backup = m.base + "/before/main.py"
        assert os.path.isfile(backup)

    def test_rollback_to_initial(self, proj):
        m = SnapshotManager(str(proj), snapshot_dir="snapshots")
        m.backup_before_edit(str(proj / "main.py"))
        (proj / "main.py").write_text("v2", encoding="utf-8")
        restored = m.rollback_to_initial()
        assert "main.py" in restored
        assert (proj / "main.py").read_text(encoding="utf-8") == "v1"

    def test_undo_last_edit(self, proj):
        m = SnapshotManager(str(proj), snapshot_dir="snapshots")
        m.backup_before_edit(str(proj / "main.py"))
        (proj / "main.py").write_text("v2", encoding="utf-8")
        assert m.undo_last_edit("main.py") is True
        assert (proj / "main.py").read_text(encoding="utf-8") == "v1"

    def test_undo_missing_backup(self, proj):
        m = SnapshotManager(str(proj), snapshot_dir="snapshots")
        assert m.undo_last_edit("nonexist.py") is False

    def test_checkpoint_and_rollback(self, proj):
        m = SnapshotManager(str(proj), snapshot_dir="snapshots")
        m.backup_before_edit(str(proj / "main.py"))
        cp = m.snapshot(reason="阶段完成")
        assert cp.id
        # 修改后回滚到检查点
        (proj / "main.py").write_text("v3", encoding="utf-8")
        restored = m.rollback_checkpoint(cp.id)
        assert "main.py" in restored
        assert (proj / "main.py").read_text(encoding="utf-8") == "v1"

    def test_list_checkpoints(self, proj):
        m = SnapshotManager(str(proj), snapshot_dir="snapshots")
        m.backup_before_edit(str(proj / "main.py"))
        m.snapshot(reason="a")
        m.snapshot(reason="b")
        cps = m.list_checkpoints()
        assert len(cps) == 2
        assert cps[0].reason == "a"

    def test_rollback_checkpoint_missing_raises(self, proj):
        m = SnapshotManager(str(proj), snapshot_dir="snapshots")
        with pytest.raises(ValueError, match="检查点不存在"):
            m.rollback_checkpoint("nope")

    def test_max_keep_trims(self, proj):
        m = SnapshotManager(str(proj), snapshot_dir="snapshots", max_keep=2)
        for i in range(4):
            (proj / f"f{i}.txt").write_text("x", encoding="utf-8")
            m.backup_before_edit(str(proj / f"f{i}.txt"))
            m.snapshot(reason=f"{i}")
        assert len(m.list_checkpoints()) == 2

    def test_outside_watch_rejected(self, proj, tmp_path):
        m = SnapshotManager(str(proj), snapshot_dir="snapshots")
        outside = tmp_path / "outside.py"
        outside.write_text("x", encoding="utf-8")
        with pytest.raises(ValueError, match="快照只覆盖"):
            m.backup_before_edit(str(outside))

    def test_dual_root_watch(self, tmp_path):
        """双根：快照落 agent 根，恢复写回学习者项目。"""
        agent_root = tmp_path / "agent"
        learner = tmp_path / "learner"
        learner.mkdir()
        (learner / "a.py").write_text("v1", encoding="utf-8")
        m = SnapshotManager(str(agent_root), snapshot_dir="snapshots", watch_root=str(learner))
        m.backup_before_edit(str(learner / "a.py"))
        (learner / "a.py").write_text("v2", encoding="utf-8")
        m.rollback_to_initial(["a.py"])
        assert (learner / "a.py").read_text(encoding="utf-8") == "v1"
        # 快照数据落在 agent 根
        assert os.path.isfile(os.path.join(str(agent_root), "snapshots", "before", "a.py"))
