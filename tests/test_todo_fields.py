"""TodoList 字段测试（v2.26）：条目含 id/title/content/status——前端 TodoPanel 渲染依据。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.engine.tools import TodoList


class TestTodoFields:
    def test_update_emits_all_fields(self):
        tl = TodoList()
        items = tl.update([
            {"content": "步骤一：分析题目", "status": "doing"},
            {"content": "步骤二：编写代码"},
            {"content": "步骤三：验证结果", "status": "done"},
            {"content": "坏状态", "status": "invalid"},
        ])
        assert len(items) == 4
        assert items[0] == {
            "id": "t0", "content": "步骤一：分析题目",
            "title": "步骤一：分析题目", "status": "doing",
        }
        # id 序号递增、title=content、非法状态归一 pending
        assert [i["id"] for i in items] == ["t0", "t1", "t2", "t3"]
        assert all(i["title"] == i["content"] for i in items)
        assert items[3]["status"] == "pending"

    def test_empty_input(self):
        tl = TodoList()
        assert tl.update([]) == []
        assert tl.update(None) == []
