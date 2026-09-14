"""事件总线 — 统一事件发射与订阅。

当前占位实现（单进程回调列表），将来可替换为 Redis / RabbitMQ / Kafka 等
消息队列后端——调用方只依赖 EventBus.emit() / EventBus.on()，不感知传输层。

设计原则：
  - agent 只发射事件（emit），不关心谁在听。
  - surface（cli/server）订阅感兴趣的事件（on），各自处理渲染。
  - 审计、日志、监控等横切关注点各自订阅，不打乱主流程。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

logger = logging.getLogger(__name__)


class EventType(str, Enum):
    TEXT_DELTA = "text_delta"
    TOOL_START = "tool_start"
    TOOL_DONE = "tool_done"
    TOOL_VETO = "tool_veto"  # 安全策略拒绝工具调用（审计轨迹）
    TODO_CHANGE = "todo_change"
    ASK_USER = "ask_user"
    PHASE_CHANGE = "phase_change"
    STYLE_CHANGE = "style_change"
    MODE_CHANGE = "mode_change"  # 会话模式切换（teaching <-> casual，记忆门控总开关）
    CONFIRM_REQUIRED = "confirm_required"
    TURN_START = "turn_start"
    TURN_END = "turn_end"
    ERROR = "error"


@dataclass
class Event:
    type: EventType
    data: dict[str, Any] = field(default_factory=dict)


class EventBus:
    """轻量事件总线：订阅者列表模式。

    典型用法:
        bus = EventBus()
        bus.on("text_delta", lambda e: print(e.data["text"], end=""))
        bus.emit(Event(EventType.TEXT_DELTA, {"text": "Hello"}))
    """

    def __init__(self):
        self._handlers: dict[str, list[Callable[[Event], None]]] = {}

    def on(self, event_type: str, handler: Callable[[Event], None]) -> None:
        self._handlers.setdefault(event_type, []).append(handler)

    def off(self, event_type: str, handler: Callable[[Event], None]) -> None:
        if event_type in self._handlers:
            self._handlers[event_type] = [h for h in self._handlers[event_type] if h is not handler]

    def emit(self, event: Event) -> None:
        for handler in self._handlers.get(event.type.value, ()):
            try:
                handler(event)
            except Exception as e:  # noqa: BLE001 — 单个订阅者异常不阻断其他订阅者
                # v2.26 评审 P3：记录异常——审计/追踪回调失败此前完全静默，排查困难
                logger.warning("事件订阅者异常（%s → %s）: %s", event.type.value, getattr(handler, "__name__", handler), e)

    def clear(self) -> None:
        self._handlers.clear()
