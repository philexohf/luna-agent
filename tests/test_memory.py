"""MemoryStore 测试 — namespace 强制隔离 / learner 目录落点。"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.teaching.memory import MemoryStore  # noqa: E402


def _norm(p):
    return os.path.normpath(str(p))


def test_missing_namespace_rejected(tmp_path):
    """空 namespace 必须拒绝：防止记忆静默串到公共目录 memory/learner/。"""
    with pytest.raises(ValueError, match="namespace"):
        MemoryStore(str(tmp_path))


def test_set_namespace_empty_rejected(tmp_path):
    store = MemoryStore(str(tmp_path), namespace="luna")
    with pytest.raises(ValueError, match="namespace"):
        store.set_namespace("")


def test_base_lands_in_learner_dir(tmp_path):
    """双层存储（ADR #19）：导师层 = memory/<style>/learner/<user_id>/。"""
    store = MemoryStore(str(tmp_path), namespace="luna")
    expected = _norm(Path(tmp_path) / "luna_agent" / "memory" / "luna" / "learner" / "default")
    assert _norm(store.base) == expected


def test_namespace_switch_moves_base(tmp_path):
    store = MemoryStore(str(tmp_path), namespace="luna")
    store.set_namespace("artemis")
    expected = _norm(Path(tmp_path) / "luna_agent" / "memory" / "artemis" / "learner" / "default")
    assert _norm(store.base) == expected


def test_user_dimension_in_base(tmp_path):
    """user_id 参与导师层路径：不同学员的导师记忆互不干扰。"""
    a = MemoryStore(str(tmp_path), namespace="luna", user_id="alice")
    b = MemoryStore(str(tmp_path), namespace="luna", user_id="bob")
    assert _norm(a.base) != _norm(b.base)
    assert _norm(a.base).endswith("alice")
    assert _norm(b.base).endswith("bob")
