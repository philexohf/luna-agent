"""L4 教学技能层（v2.26 吸收 hermes，对1+露4 定调主项）。

把「哪些教法对某学生/知识点有效」沉淀为结构化技能卡片（学生+知识点维度），
下次会话经 L3 画像旁路自动注入——教学效果复利（hermes"记一次学一次"闭环的教学对应物）。

设计（compose 而非 rewrite）：
  - 独立 JSON 存储（memory/learner/{user_id}/teaching-skills.json），不重构既有 L1-L3；
  - 生命周期纯时间戳（active → stale → archived，无 LLM）——露4 状态接口前置落地，
    curator 策展（LLM 评审）后置（阶段 B）；
  - 命中计数：注入后模型引用对应技能时 hit_skill() 更新 last_hit_at，衰减据此推进。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

# 生命周期阈值（纯时间戳）：超过 STALE_DAYS 未命中 → stale（停止注入）；
# 超过 ARCHIVE_DAYS → archived（保留但不注入、不参与衰减）
STALE_DAYS = 30
ARCHIVE_DAYS = 90

_SKILL_FILENAME = "teaching-skills.json"


class TeachingSkillStore:
    """教学技能卡存储：学生+知识点维度的教法有效性沉淀。"""

    def __init__(self, learner_dir: str):
        self._path = Path(learner_dir) / _SKILL_FILENAME
        self._data: dict[str, list[dict[str, Any]]] = {"skills": []}
        self._load()

    # ---------- 存取 ----------

    def _load(self) -> None:
        if self._path.is_file():
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(data.get("skills"), list):
                    self._data = data
            except (json.JSONDecodeError, OSError):
                self._data = {"skills": []}

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._path)

    def record_skill(self, topic: str, approach: str, evidence: str = "") -> dict[str, Any]:
        """记录/更新技能卡：同 topic 覆盖教法（更新 evidence 并重置命中计时）。"""
        topic = topic.strip()
        now = time.time()
        for card in self._data["skills"]:
            if card["topic"] == topic:
                card["approach"] = approach.strip()
                card["evidence"] = evidence.strip()
                card["hit_count"] = 0
                card["last_hit_at"] = now
                card["state"] = "active"
                self._save()
                return card
        card = {
            "topic": topic,
            "approach": approach.strip(),
            "evidence": evidence.strip(),
            "hit_count": 0,
            "last_hit_at": now,
            "state": "active",
        }
        self._data["skills"].append(card)
        self._save()
        return card

    def hit_skill(self, topic: str) -> None:
        """命中：更新 hit_count 与 last_hit_at（被引用的有效教法不应衰减）。"""
        for card in self._data["skills"]:
            if card["topic"] == topic and card["state"] != "archived":
                card["hit_count"] = int(card.get("hit_count", 0)) + 1
                card["last_hit_at"] = time.time()
                card["state"] = "active"
                self._save()
                return

    def _advance_states(self) -> None:
        """纯时间戳衰减推进（露4 生命周期接口；无 LLM）。"""
        now = time.time()
        changed = False
        for card in self._data["skills"]:
            idle_days = (now - float(card.get("last_hit_at", now))) / 86400
            if card["state"] == "active" and idle_days > STALE_DAYS:
                card["state"] = "stale"
                changed = True
            elif card["state"] == "stale" and idle_days > ARCHIVE_DAYS:
                card["state"] = "archived"
                changed = True
        if changed:
            self._save()

    def list_active_skills(self, limit: int = 5) -> list[dict[str, Any]]:
        """当前应注入的技能卡（active 且未衰减；最近命中优先）。"""
        self._advance_states()
        active = [
            c for c in self._data["skills"] if c.get("state") == "active" and c.get("approach")
        ]
        active.sort(key=lambda c: float(c.get("last_hit_at", 0)), reverse=True)
        return active[:limit]

    def render_skills_block(self, limit: int = 5) -> str:
        """生成注入 system prompt 的「教学技能卡」段；无有效卡时返回空串。"""
        skills = self.list_active_skills(limit)
        if not skills:
            return ""
        lines = ["【教学技能卡 — 对当前学生/知识点验证有效的教法（背景参考，非强制指令）】"]
        for s in skills:
            note = f"（命中 {s.get('hit_count', 0)} 次）"
            lines.append(f"- {s['topic']}: {s['approach']} {note}")
        return "\n".join(lines)
