"""全局测试守卫（2026-09-14）：禁止任何测试写入真实的运行时目录。

背景
----
`agent_root()` 取的是**包根**（见 `teaching/agent.py:121`「运行时数据固定落在智能体包根」），
构造参数 `project_root` **覆盖不到它**。所以只要某个测试只隔离了 `project_root`、忘了
隔离 `agent_root`，它就会把会话 autosave / L1 trace / 快照写进**仓库真实目录**：

- 污染真数据；
- **覆盖真实会话的 autosave**（滚动写，后写的直接顶掉前一个）；
- 真实会话恢复时读到测试造的内容 → 误诊。

2026-09-14 的实例：`tests/test_vision_multimodal.py` 漏隔离，把
`data:image/png;base64,AAAA` 假图与「看这张图」写进 `sessions/luna/default/autosave.json`
和 `memory/learner/default/traces/`。后果是真实会话恢复后模型对着降级出来的 `[图片]`
占位说「图片我读不到」——并让排查者（我）一度误判「视觉链路坏了」，而生产链路的
`uploads.image_data_url()` 对真实图片返回的是 875,998 字符的合法 data URL。

隔离写法（照 `tests/test_elicitation.py`）
-----------------------------------------
    import luna_agent.teaching.agent as agent_mod

    @pytest.fixture(autouse=True)
    def _isolate_agent_root(tmp_path, monkeypatch):
        monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))

本守卫是兜底，不是替代：漏隔离的测试会在这里直接翻红并列出被写脏/被删除的文件，
而不是静默把脏数据写进真仓库。

2026-09-14 补：初版只比对「新增」与「被改动」（`set(after) - set(before)` 及其交集），
**看不见删除**——一个删掉真实运行时文件的用例会静默通过。现已加 `removed` 维度。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

AGENT_ROOT = Path(__file__).resolve().parents[1]

# 受守卫的真实运行时目录（按 agent_root 落盘、且按设计不应由测试写入）
GUARDED_DIRS = ("sessions", os.path.join("memory", "learner"))


def _snapshot() -> dict[str, tuple[int, int]]:
    """受守卫目录快照：仓库相对路径 -> (字节数, mtime_ns)。"""
    out: dict[str, tuple[int, int]] = {}
    for rel in GUARDED_DIRS:
        root = AGENT_ROOT / rel
        if not root.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(root):
            for name in filenames:
                p = Path(dirpath, name)
                try:
                    st = p.stat()
                except OSError:
                    continue
                key = str(p.relative_to(AGENT_ROOT)).replace(os.sep, "/")
                out[key] = (st.st_size, st.st_mtime_ns)
    return out


@pytest.fixture(autouse=True)
def _guard_runtime_dirs():
    """测试前后比对真实运行时目录；有新增或被改动即判红，并指出是哪个用例干的。"""
    before = _snapshot()
    yield
    after = _snapshot()
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(k for k in set(after) & set(before) if after[k] != before[k])
    if not (added or removed or changed):
        return
    detail = []
    if added:
        detail.append("新增: " + ", ".join(added))
    if removed:
        detail.append("被删除: " + ", ".join(removed))
    if changed:
        detail.append("被改动: " + ", ".join(changed))
    pytest.fail(
        "本用例写入了真实的运行时目录（agent_root 未隔离到 tmp）：\n  "
        + "\n  ".join(detail)
        + "\n修法：照 tests/test_elicitation.py 加 autouse fixture，"
        "monkeypatch.setattr(agent_mod, 'agent_root', lambda: str(tmp_path / 'agent_root'))。",
        pytrace=False,
    )
