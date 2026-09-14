"""三层记忆：L1 事件追踪 → L2 表面摘要 → L3 学习者画像。

不替换现有 MemoryStore，在其上叠加 L1/L3，compose 而非 rewrite。

L1 — 事件追踪：每次 tool_call / user_msg / quiz_answer 追加一行 jsonl。
L3 — 学习者画像：LLM 定期综合 L2 记忆生成强项/弱项/进度/偏好。
"""

import json
import os
import time
from dataclasses import dataclass
from typing import Optional

# L3 画像合成的**读取面**（2026-09-14）：event_count / recent_events 只遍历这几个 surface。
#
# "casual"（闲聊模式事件）**故意不在其中** —— 画像合成的读取面天然覆盖不到它，
# 这是 casual 记忆门控的结构性一半；另一半是 agent._synthesize_profile 里的显式过滤
# （防跨模式串味：casual 聊完切回 teaching，teaching 那轮照样会捞到那批事件）。
# 新增 surface 时注意：加进来 = 该表面的事件进入学习画像。
SYNTHESIS_SURFACES = ("chat", "quiz", "code", "memory")


@dataclass
class TraceEvent:
    ts: str               # ISO 时间戳
    event_type: str       # "tool_call" | "tool_result" | "user_msg" | "assistant_msg" | "quiz_answer" | "phase_change" | "style_change" | "mode_change"
    surface: str          # "chat" | "quiz" | "code" | "memory" | "casual"
    summary: str          # 一行摘要
    detail: dict          # 结构化详情

    def to_line(self) -> str:
        return json.dumps({
            "ts": self.ts,
            "event_type": self.event_type,
            "surface": self.surface,
            "summary": self.summary,
            "detail": self.detail,
        }, ensure_ascii=False)


class TraceWriter:
    """L1 事件追踪器：追加式 jsonl，按 surface + 日期分文件。

    2026-08-16 双层存储（ADR #19）：base_dir 即最终存储目录
    （调用方传入 memory/learner/{user_id}——用户层共享学情），不再自行追加 "learner"。
    """

    def __init__(self, base_dir: str, user_id: str = "default"):
        self.base = os.path.abspath(base_dir)
        self.user_id = user_id
        os.makedirs(self.base, exist_ok=True)

    def append(self, event: TraceEvent) -> str:
        date = event.ts[:10]
        dir_path = os.path.join(self.base, "traces", event.surface)
        os.makedirs(dir_path, exist_ok=True)
        path = os.path.join(dir_path, f"{date}.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(event.to_line() + "\n")
        return path

    def read_surface(self, surface: str, date: Optional[str] = None) -> list[dict]:
        """读取某个 surface 的当日追踪。"""
        if date is None:
            date = time.strftime("%Y-%m-%d")
        path = os.path.join(self.base, "traces", surface, f"{date}.jsonl")
        if not os.path.isfile(path):
            return []
        events: list[dict] = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                stripped = line.strip()
                if stripped:
                    try:
                        events.append(json.loads(stripped))
                    except json.JSONDecodeError:
                        continue
        return events

    def recent_events(self, surfaces: Optional[list[str]] = None, n: int = 50, date: Optional[str] = None) -> list[dict]:
        """最近 N 条事件。surfaces=None 表示跨 SYNTHESIS_SURFACES（不含 casual）。"""
        if date is None:
            date = time.strftime("%Y-%m-%d")
        targets = surfaces or list(SYNTHESIS_SURFACES)
        all_events: list[dict] = []
        for s in targets:
            path = os.path.join(self.base, "traces", s, f"{date}.jsonl")
            if not os.path.isfile(path):
                continue
            with open(path, encoding="utf-8") as f:
                for line in f:
                    stripped = line.strip()
                    if stripped:
                        try:
                            all_events.append(json.loads(stripped))
                        except json.JSONDecodeError:
                            continue
        all_events.sort(key=lambda e: e.get("ts", ""))
        return all_events[-n:]

    def event_count(self, surface: Optional[str] = None, date: Optional[str] = None) -> int:
        """统计事件数。surface=None 跨 SYNTHESIS_SURFACES（不含 casual）。"""
        if date is None:
            date = time.strftime("%Y-%m-%d")
        if surface:
            return len(self.read_surface(surface, date))
        total = 0
        for s in SYNTHESIS_SURFACES:
            total += len(self.read_surface(s, date))
        return total

    def cleanup_old(self, keep_days: int = 7) -> int:
        """删除超过 keep_days 天的 trace 文件，返回删除文件数。"""
        import glob as _glob
        from datetime import datetime, timedelta

        cutoff = datetime.now() - timedelta(days=keep_days)
        deleted = 0
        traces_dir = os.path.join(self.base, "traces")
        if not os.path.isdir(traces_dir):
            return 0
        for path in _glob.glob(os.path.join(traces_dir, "*/*.jsonl")):
            try:
                fname = os.path.basename(path)
                date_str = fname.replace(".jsonl", "")
                file_date = datetime.strptime(date_str, "%Y-%m-%d")
                if file_date < cutoff:
                    os.remove(path)
                    deleted += 1
            except (ValueError, OSError):
                continue
        return deleted


class LearnerProfile:
    """L3 学习者画像管理：读写 learner-profile.md，注入 system prompt。

    2026-08-16 双层存储（ADR #19）：base_dir 即最终存储目录
    （调用方传入 memory/learner/{user_id}——画像跨导师共享）。
    """

    def __init__(self, base_dir: str, user_id: str = "default"):
        self.base = os.path.abspath(base_dir)
        self.user_id = user_id
        self.path = os.path.join(self.base, "learner-profile.md")
        os.makedirs(self.base, exist_ok=True)

    def read(self) -> str:
        if not os.path.isfile(self.path):
            return ""
        try:
            with open(self.path, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    def write(self, content: str) -> None:
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(content.strip())

    def as_prompt_block(self) -> str:
        """格式化为 system prompt 注入块。"""
        profile = self.read()
        if not profile:
            return ""
        return (
            "\n\n# 学习者画像（长期记忆自动综合）\n\n"
            "以下是基于你历史学习记录自动生成的学习者档案。"
            "教学中可据此调整节奏、选择和举例风格。\n\n"
            + profile
        )

    def needs_update(self, event_count: int, threshold: int = 20) -> bool:
        """判断是否需要触发 LLM 重新综合：自上次更新后新增 >= threshold 条事件，或跨天未更新。

        无画像文件时同样要求事件数达标——切换导师后新命名空间事件很少，
        立即综合没有信息量且每轮拖慢轮尾。
        """
        if not os.path.isfile(self.path):
            return event_count >= threshold
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            return True
        last_date = time.strftime("%Y-%m-%d", time.localtime(mtime))
        today = time.strftime("%Y-%m-%d")
        return event_count >= threshold or last_date != today
