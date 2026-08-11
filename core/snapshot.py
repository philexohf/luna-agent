"""快照回滚 — 修改前自动备份 + 手动检查点 + 一键回滚。

轻量化实现（无需完整 Git）:
  - 每次代码修改前，把文件原内容备份到 before/ 目录（同路径镜像，首次备份不覆盖）
  - /snapshot 创建检查点：把当前所有已修改文件复制到 checkpoints/<id>/
  - /rollback 从指定检查点或初始状态恢复文件
  - JSON 记录修改点位，供回滚与复盘

目录结构（相对项目根）:
  luna_agent/snapshots/
    before/<相对路径>           # 文件被首次修改前的内容（初始状态）
    checkpoints/<id>/<相对路径>  # 某检查点时刻的文件内容
    index.json                   # 检查点元信息
"""

import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Checkpoint:
    id: str
    time: str
    reason: str
    files: list[str] = field(default_factory=list)


class SnapshotManager:
    def __init__(
        self,
        project_root: str,
        snapshot_dir: str = "luna_agent/snapshots",
        max_keep: int = 50,
        watch_root: str | None = None,
    ):
        # root=快照数据存储根（智能体自身目录）；watch=被追踪修改的项目根
        # 教学外部项目时两者分离：文件备份落智能体目录，恢复落学习者项目根
        self.root = os.path.abspath(project_root)
        self.watch = os.path.abspath(watch_root) if watch_root else self.root
        self.base = os.path.join(self.root, snapshot_dir)
        self.before_dir = os.path.join(self.base, "before")
        self.checkpoints_dir = os.path.join(self.base, "checkpoints")
        self.index_path = os.path.join(self.base, "index.json")
        self.max_keep = max_keep
        os.makedirs(self.before_dir, exist_ok=True)
        os.makedirs(self.checkpoints_dir, exist_ok=True)
        self._edited: set[str] = set()  # 本会话修改过的相对路径（用于检查点收集）

    # ---------- 内部工具 ----------

    def _rel(self, abs_path: str) -> str:
        abs_path = os.path.abspath(abs_path)
        if not abs_path.startswith(self.watch):
            raise ValueError(f"快照只覆盖项目根内文件: {abs_path}")
        return os.path.relpath(abs_path, self.watch)

    def _before_path(self, rel: str) -> str:
        return os.path.join(self.before_dir, rel)

    def _checkpoint_path(self, cid: str, rel: str) -> str:
        return os.path.join(self.checkpoints_dir, cid, rel)

    def _load_index(self) -> list[dict]:
        if not os.path.isfile(self.index_path):
            return []
        with open(self.index_path, encoding="utf-8") as f:
            return json.load(f)

    def _save_index(self, items: list[dict]) -> None:
        with open(self.index_path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)

    # ---------- 备份 ----------

    def backup_before_edit(self, abs_path: str) -> bool:
        """修改前调用：保存文件初始内容。首次备份不覆盖。返回是否执行了备份。"""
        if not os.path.isfile(abs_path):
            return False
        rel = self._rel(abs_path)
        self._edited.add(rel)
        dest = self._before_path(rel)
        if os.path.exists(dest):
            return False
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(abs_path, dest)
        return True

    def snapshot(self, reason: str = "manual") -> Checkpoint:
        """创建检查点：备份当前所有已修改文件到 checkpoints/<id>/。"""
        cid = time.strftime("%Y%m%d-%H%M%S")
        rels = sorted(self._edited)
        if not rels:
            rels = self._collect_existing()
        if not rels:
            return Checkpoint(id=cid, time=time.strftime("%Y-%m-%d %H:%M:%S"), reason=reason)
        for rel in rels:
            src = self._before_path(rel)  # 回滚基准：检查点记录修改前的版本
            if not os.path.exists(src):
                src = os.path.join(self.watch, rel)
            if os.path.exists(src):
                dest = self._checkpoint_path(cid, rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copy2(src, dest)
        item = {
            "id": cid,
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "reason": reason,
            "files": rels,
        }
        index = self._load_index()
        index.append(item)
        # 保留最近 max_keep 个检查点
        if len(index) > self.max_keep:
            for old in index[:-self.max_keep]:
                shutil.rmtree(self._checkpoint_path(old["id"], ""), ignore_errors=True)
            index = index[-self.max_keep:]
        self._save_index(index)
        return Checkpoint(**item)

    def _collect_existing(self) -> list[str]:
        """没有修改记录时，收集 before/ 下已备份的文件。"""
        rels: list[str] = []
        for dirpath, _, filenames in os.walk(self.before_dir):
            for fn in filenames:
                rels.append(os.path.relpath(os.path.join(dirpath, fn), self.before_dir))
        return rels

    def list_checkpoints(self) -> list[Checkpoint]:
        return [Checkpoint(**item) for item in self._load_index()]

    def list_edited(self) -> list[str]:
        return sorted(self._edited)

    # ---------- 回滚 ----------

    def rollback_to_initial(self, paths: list[str] | None = None) -> list[str]:
        """回滚到初始状态（所有文件改前版本）。返回已恢复的相对路径列表。"""
        restored: list[str] = []
        targets = paths or self._collect_existing()
        for rel in targets:
            src = self._before_path(rel)
            if not os.path.isfile(src):
                continue
            dest = os.path.join(self.watch, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(src, dest)
            restored.append(rel)
        return restored

    def rollback_checkpoint(self, cid: str) -> list[str]:
        """从指定检查点恢复（若该检查点无文件，则回滚到初始状态）。"""
        cp_dir = self._checkpoint_path(cid, "")
        if not os.path.isdir(cp_dir):
            raise ValueError(f"检查点不存在: {cid}")
        restored: list[str] = []
        for dirpath, _, filenames in os.walk(cp_dir):
            for fn in filenames:
                rel = os.path.relpath(os.path.join(dirpath, fn), cp_dir)
                dest = os.path.join(self.watch, rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                shutil.copy2(os.path.join(dirpath, fn), dest)
                restored.append(rel)
        return restored

    def undo_last_edit(self, rel: str) -> bool:
        """撤销对单个文件的修改（恢复初始版本）。"""
        src = self._before_path(rel)
        if not os.path.isfile(src):
            return False
        dest = os.path.join(self.watch, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(src, dest)
        return True
