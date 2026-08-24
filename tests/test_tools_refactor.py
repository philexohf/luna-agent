"""v2.26 评审重构测试：失败标记单一事实来源 / 二进制嗅探公共函数 / 保护检查抽取。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.engine.tools import FAILED_MARKERS, is_failed_result
from luna_agent.engine.uploads import is_binary_head


class TestIsFailedResult:
    def test_all_markers_covered(self):
        assert len(FAILED_MARKERS) == 11

    def test_interception_texts(self):
        samples = [
            "[run-failed] 命令执行失败",
            "工具执行异常: boom",
            "参数错误: 缺少 path",
            "参数校验失败: path 必填",
            "该命令包含被禁止的片段: rm",
            "用户拒绝了命令审批: del",
            "安全拒绝: 命令不在白名单内",
            "[doom-loop] 已连续 3 次相同调用",
            "路径越出项目根目录: ../x",
            "该路径位于受保护区域，禁止修改: engine/agent.py",
            "禁止修改此类型文件（.exe）",
        ]
        for s in samples:
            assert is_failed_result(s), f"未识别失败: {s}"

    def test_normal_result_not_failed(self):
        assert is_failed_result("文件内容 abc") is False
        assert is_failed_result("") is False
        # 不以标记开头的相似文本不误判（参数错误收紧为带冒号前缀）
        assert is_failed_result("参数错误地处理了") is False
        assert is_failed_result("受保护区域外的普通文本") is False


class TestIsBinaryHead:
    def test_null_byte_detected(self):
        assert is_binary_head(b"\x00\x01\x02") is True
        assert is_binary_head(b"abc\x00def") is True

    def test_text_passes(self):
        assert is_binary_head(b"hello world") is False
        assert is_binary_head("中文文本".encode("utf-8")) is False

    def test_short_data(self):
        assert is_binary_head(b"\x00") is True
        assert is_binary_head(b"") is False
