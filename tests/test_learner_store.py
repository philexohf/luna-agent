"""学员档案存储测试 — 双层存储（ADR #19）：用户层学情 + 旧数据迁移。"""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.learner_store import (  # noqa: E402
    LearnerStore,
    migrate_legacy_memory,
    purge_user_profile,
)


class TestLearnerStore:
    def test_base_is_user_scoped(self, tmp_path):
        a = LearnerStore(str(tmp_path / "root"), user_id="alice")
        b = LearnerStore(str(tmp_path / "root"), user_id="bob")
        assert a.base != b.base
        assert a.base.endswith(os.path.join("memory", "learner", "alice"))

    def test_wrong_book_append_and_read(self, tmp_path):
        s = LearnerStore(str(tmp_path / "root"), user_id="alice")
        s.append_wrong("语文-多音字", "题目：…… 答案：……")
        s.append_wrong("语文-多音字", "第二道：……")
        topics = s.wrong_topics()
        assert topics == ["语文-多音字"]
        content = s.read_wrong("语文-多音字")
        assert "题目" in content and "第二道" in content
        assert s.wrong_mtime("语文-多音字") > 0

    def test_json_state_roundtrip(self, tmp_path):
        s = LearnerStore(str(tmp_path / "root"), user_id="alice")
        s.save_json("learning-path.json", {"nodes": {"a": "mastered"}})
        assert s.load_json("learning-path.json")["nodes"]["a"] == "mastered"
        assert s.load_json("missing.json") is None


class TestMigration:
    def _mk_legacy(self, root: Path):
        legacy = root / "memory" / "luna" / "learner"
        legacy.mkdir(parents=True)
        (legacy / "quiz-wrong-语文-多音字.md").write_text("错题内容", encoding="utf-8")
        (legacy / "learner-profile.md").write_text("画像", encoding="utf-8")
        (legacy / "learning-path.json").write_text(json.dumps({"nodes": {"a": "mastered"}}), encoding="utf-8")
        (legacy / "quiz-session.json").write_text(json.dumps({"count": 5}), encoding="utf-8")
        (legacy / "自定义记忆.md").write_text("导师层 L2", encoding="utf-8")
        traces = legacy / "traces" / "chat"
        traces.mkdir(parents=True)
        (traces / "2026-08-12.jsonl").write_text("{}", encoding="utf-8")

    def test_migrates_legacy_layout(self, tmp_path):
        root = tmp_path / "root"
        self._mk_legacy(root)
        result = migrate_legacy_memory(str(root))
        assert result["moved"] >= 5
        user_base = root / "memory" / "learner" / "default"
        assert (user_base / "wrong" / "语文-多音字.md").is_file()
        assert (user_base / "learner-profile.md").is_file()
        assert (user_base / "learning-path.json").is_file()
        assert (user_base / "quiz-session.json").is_file()
        assert (user_base / "traces" / "chat" / "2026-08-12.jsonl").is_file()
        style_base = root / "memory" / "luna" / "learner" / "default"
        assert (style_base / "自定义记忆.md").is_file()

    def test_migration_idempotent(self, tmp_path):
        root = tmp_path / "root"
        self._mk_legacy(root)
        first = migrate_legacy_memory(str(root))["moved"]
        second = migrate_legacy_memory(str(root))["moved"]
        assert first > 0
        assert second == 0  # 已迁移：不再重复搬移


class TestPurgeUserProfile:
    """v2.14「账号+档案」删除：用户层 + 导师层一起清除。"""

    def _seed(self, root: Path, user: str):
        s = LearnerStore(str(root), user_id=user)
        s.append_wrong("语文-多音字", "题目……")
        s.save_json("learning-path.json", {"nodes": {"a": "mastered"}})
        mentor_dir = root / "memory" / "yaoji" / "learner" / user
        mentor_dir.mkdir(parents=True)
        (mentor_dir / "L2记忆.md").write_text("导师层", encoding="utf-8")
        sess_dir = root / "sessions" / "luna" / user
        sess_dir.mkdir(parents=True)
        (sess_dir / "会话.json").write_text("{}", encoding="utf-8")

    def test_purge_removes_both_layers(self, tmp_path):
        root = tmp_path / "root"
        self._seed(root, "alice")
        self._seed(root, "bob")
        result = purge_user_profile(str(root), "alice")
        assert result["removed"] >= 4
        assert not (root / "memory" / "learner" / "alice").exists()
        assert not (root / "memory" / "yaoji" / "learner" / "alice").exists()
        assert not (root / "sessions" / "luna" / "alice").exists()  # 会话存档一并清除
        # bob 不受影响
        assert (root / "memory" / "learner" / "bob").is_dir()

    def test_purge_default_rejected(self, tmp_path):
        root = tmp_path / "root"
        self._seed(root, "default")
        result = purge_user_profile(str(root), "default")
        assert result["removed"] == 0
        assert (root / "memory" / "learner" / "default").is_dir()

    def test_purge_path_traversal_blocked(self, tmp_path):
        root = tmp_path / "root"
        self._seed(root, "alice")
        result = purge_user_profile(str(root), "../../etc")
        assert result["removed"] == 0
        assert (root / "memory" / "learner" / "alice").is_dir()

    def test_purge_missing_user_ok(self, tmp_path):
        result = purge_user_profile(str(tmp_path / "root"), "ghost")
        assert result["removed"] == 0
