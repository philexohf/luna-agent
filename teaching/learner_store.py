"""学员档案存储 — 用户层共享学情（跨导师连续）+ 旧数据迁移。

双层存储架构（2026-08-16，ADR #19）：
  用户层 memory/learner/{user_id}/ —— 画像 / 错题本 / 学习路径 / 测验会话 / 追踪，
    切换导师不丢学情；
  导师层 memory/<style>/learner/{user_id}/ —— 导师×学员个性化 L2 记忆
    （MemoryStore 管理，本模块不管）。
"""

import json
import os
import re
import shutil
import time
from typing import Any

_SAFE_RE = re.compile(r"[^\w\u4e00-\u9fff-]+")


def safe_name(text: str) -> str:
    s = _SAFE_RE.sub("-", str(text).strip()).strip("-").lower()
    return s or "misc"


class LearnerStore:
    """用户层学情存储：memory/learner/{user_id}/ 下的画像/错题/学习路径/测验会话。"""

    def __init__(self, agent_root: str, user_id: str = "default"):
        self.root = os.path.abspath(agent_root)
        self.user_id = safe_name(user_id)
        self.base = os.path.join(self.root, "memory", "learner", self.user_id)
        os.makedirs(self.base, exist_ok=True)

    # ---------- 错题本 ----------

    def _wrong_path(self, topic: str) -> str:
        return os.path.join(self.base, "wrong", f"{safe_name(topic)}.md")

    def wrong_topics(self) -> list[str]:
        d = os.path.join(self.base, "wrong")
        if not os.path.isdir(d):
            return []
        return sorted(
            f[:-3] for f in os.listdir(d) if f.endswith(".md")
        )

    def read_wrong(self, topic: str) -> str:
        p = self._wrong_path(topic)
        if not os.path.isfile(p):
            return ""
        with open(p, encoding="utf-8", errors="replace") as f:
            return f.read()

    def append_wrong(self, topic: str, content: str) -> str:
        p = self._wrong_path(topic)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        block = f"\n## {time.strftime('%Y-%m-%d %H:%M')}\n{content.strip()}\n"
        if not os.path.isfile(p):
            block = f"# {topic}\n{block}"
        with open(p, "a", encoding="utf-8") as f:
            f.write(block)
        return p

    def wrong_mtime(self, topic: str) -> float:
        try:
            return os.path.getmtime(self._wrong_path(topic))
        except OSError:
            return 0

    # ---------- 测验会话 / 学习路径（JSON 状态）----------

    def _json_path(self, name: str) -> str:
        return os.path.join(self.base, name)

    def load_json(self, name: str) -> dict[str, Any] | None:
        p = self._json_path(name)
        if not os.path.isfile(p):
            return None
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return None

    def save_json(self, name: str, data: dict[str, Any]) -> None:
        p = self._json_path(name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        # 原子写（tmp + os.replace）：中途失败不留下损坏 JSON（审核 P3）
        tmp = f"{p}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)

    def append_chain_run(self, record: dict[str, Any]) -> str:
        """追加一次教学链路执行记录（chain-runs.json，保留最近 50 次）。

        v2.16 链路忠实可观测：每步信号/outcome/耗时/超时落盘——学情画像被链路驱动，
        也为后续「画像驱动教学」提供数据源。
        """
        name = "chain-runs.json"
        data = self.load_json(name) or {}
        runs = data.get("runs", [])
        if not isinstance(runs, list):
            runs = []
        runs.append(record)
        data["runs"] = runs[-50:]
        self.save_json(name, data)
        return self._json_path(name)

    # 兼容旧代码的常用路径访问
    @property
    def quiz_session_path(self) -> str:
        return self._json_path("quiz-session.json")

    @property
    def learning_path_path(self) -> str:
        return self._json_path("learning-path.json")


def migrate_legacy_memory(agent_root: str) -> dict[str, int]:
    """把旧「导师级 learner 目录」数据迁移到双层结构（一次性、幂等）。

    旧布局 memory/<style>/learner/ 直接存放：
      - 共享类（quiz-wrong-*、learner-profile.md、traces/、learning-path.json、
        quiz-session.json）→ memory/learner/default/
      - 导师层 L2 记忆（其余 *.md）→ memory/<style>/learner/default/
    返回 {"moved": n} 供日志。
    """
    memory_root = os.path.join(os.path.abspath(agent_root), "memory")
    if not os.path.isdir(memory_root):
        return {"moved": 0}
    moved = 0
    for style in os.listdir(memory_root):
        legacy = os.path.join(memory_root, style, "learner")
        if not os.path.isdir(legacy):
            continue
        # 已有 user 子目录 → 已迁移，跳过
        entries = os.listdir(legacy)
        if any(os.path.isdir(os.path.join(legacy, e)) and e not in ("traces", "wrong") for e in entries):
            # 已经含 user 子目录结构（新布局）——跳过整体迁移
            continue
        user_base = os.path.join(memory_root, "learner", "default")
        style_base = os.path.join(memory_root, style, "learner", "default")
        for entry in entries:
            src = os.path.join(legacy, entry)
            if entry == "traces":
                dst = os.path.join(user_base, "traces")
            elif entry in ("learner-profile.md", "learning-path.json", "quiz-session.json", "quiz-review-state.json"):
                dst = os.path.join(user_base, entry)
            elif entry.startswith("quiz-wrong-"):
                dst = os.path.join(user_base, "wrong", entry[len("quiz-wrong-"):])
            elif entry.endswith(".md") or entry.endswith(".json"):
                dst = os.path.join(style_base, entry)
            else:
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.isfile(src) and not os.path.exists(dst):
                shutil.move(src, dst)
                moved += 1
            elif os.path.isdir(src) and not os.path.exists(dst):
                shutil.move(src, dst)
                moved += 1
            elif os.path.isdir(src):
                # traces 目录已存在目标：逐文件合并
                for f in os.listdir(src):
                    fp = os.path.join(src, f)
                    if os.path.isfile(fp) and not os.path.exists(os.path.join(dst, f)):
                        shutil.move(fp, os.path.join(dst, f))
                        moved += 1
        # 迁移后清理：legacy 目录为空则删除，避免旧数据残留（rmdir 只删空目录，安全）
        if not os.listdir(legacy):
            os.rmdir(legacy)
    return {"moved": moved}


def purge_user_profile(agent_root: str, user_id: str) -> dict[str, int]:
    """删除某学员的全部学情档案（v2.14「账号+档案」删除选项）。

    覆盖三层：memory/learner/{user}/（用户层）+ memory/<style>/learner/{user}/（导师层）
    + sessions/<style>/{user}/（会话存档，2026-08-16 会话按用户隔离后一并清除）。
    安全：user_id 先过 safe_name（防路径穿越）；拒绝 "default"（未登录档案兜底，禁删）；
    返回 {"removed": n} 删除的文件数，供日志。
    """
    user = safe_name(user_id)
    if user in ("default", "misc") or not user:
        return {"removed": 0, "error": "default 档案不允许清除"}
    memory_root = os.path.join(os.path.abspath(agent_root), "memory")
    removed = 0
    # 用户层
    targets = [os.path.join(memory_root, "learner", user)]
    # 导师层：memory/<style>/learner/<user>/
    if os.path.isdir(memory_root):
        for style in os.listdir(memory_root):
            if style == "learner":
                continue
            style_dir = os.path.join(memory_root, style)
            if os.path.isdir(style_dir):
                targets.append(os.path.join(style_dir, "learner", user))
    # 会话存档：sessions/<style>/<user>/
    sessions_root = os.path.join(os.path.abspath(agent_root), "sessions")
    if os.path.isdir(sessions_root):
        for style in os.listdir(sessions_root):
            targets.append(os.path.join(sessions_root, style, user))
    for t in targets:
        if os.path.isdir(t):
            removed += sum(len(files) for _, _, files in os.walk(t))
            shutil.rmtree(t)
    return {"removed": removed}
