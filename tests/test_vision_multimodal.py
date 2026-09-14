"""视觉多模态接入测试（v2.24）：图片上传 + 消息 parts 组装 + 历史图片裁剪 + 持久化。"""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.engine import messages as msg_mod
from luna_agent.engine.uploads import (
    ALLOWED_EXTS, IMAGE_EXTS, image_data_url, save_upload,
)
import luna_agent.teaching.agent as agent_mod  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_agent_root(tmp_path, monkeypatch):
    """agent_root() 默认是全局包根——隔离到临时目录，避免测试污染真实数据。

    2026-09-14 修：本文件此前只覆盖 project_root，但**运行时数据（会话 autosave、L1 traces、
    快照）全部以 agent_root（包根）为基准落盘**，project_root 覆盖不到它（见
    teaching/agent.py:121「运行时数据固定落在智能体包根」）。后果：跑一次本文件就在真实
    `sessions/` 与 `memory/learner/` 留下 autosave + trace（内含 `data:image/png;base64,AAAA`
    假图与「看这张图」），真实会话恢复时读到这些垃圾 → 模型对着 `[图片]` 占位说「读不到图」。
    """
    monkeypatch.setattr(agent_mod, "agent_root", lambda: str(tmp_path / "agent_root"))


def _mk_agent(tmp_path, monkeypatch):
    from luna_agent.teaching.agent import TeachingAgent

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    return TeachingAgent(
        project_root=str(tmp_path / "proj"),
        config_path=str(tmp_path / "nonexistent.yaml"),
        fresh=True,
    )


def _delta(**kw):
    return SimpleNamespace(**kw)


def _chunk(delta):
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])


class TestUploadImage:
    def test_image_allowed(self):
        assert IMAGE_EXTS.issubset(ALLOWED_EXTS)

    def test_save_and_data_url(self, tmp_path):
        cfg = {"max_size_mb": 50}
        png = (b"\x89PNG\r\n\x1a\n" + b"\x00" * 40)
        ok, fid, meta = save_upload(str(tmp_path), "pic.png", png, cfg)
        assert ok and meta["ext"] == ".png"
        url = image_data_url(str(tmp_path), fid)
        assert url and url.startswith("data:image/png;base64,")

    def test_non_image_returns_none(self, tmp_path):
        cfg = {"max_size_mb": 50}
        save_upload(str(tmp_path), "a.txt", b"hello", cfg)
        # 没有图片原文件；用不存在的 file_id
        assert image_data_url(str(tmp_path), "deadbeefcafe") is None

    def test_invalid_image_rejected(self, tmp_path):
        """无效图（内容与扩展名不符）上传即拒绝——防历史会话被 400 毒化。"""
        cfg = {"max_size_mb": 50}
        ok, err, _ = save_upload(str(tmp_path), "fake.png", b"not a png at all", cfg)
        assert not ok and "无效" in err
        assert list(Path(tmp_path).iterdir()) == []  # 不残留垃圾文件

    def test_png_magic_passes(self, tmp_path):
        cfg = {"max_size_mb": 50}
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
        ok, _, meta = save_upload(str(tmp_path), "ok.png", png, cfg)
        assert ok


class TestUserContentBuild:
    def test_image_parts_appended(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch)
        llm = Mock()
        llm.chat_stream = Mock(side_effect=lambda messages, tools=None: iter([]))
        llm.last_usage = None
        llm.config = SimpleNamespace(effective_model=lambda: "deepseek-v4-flash-vision-exp")
        agent.llm = llm
        imgs = ["data:image/png;base64,AAAA"]
        agent.chat("看这张图", images=imgs)
        user_msg = [m for m in agent.messages if m["role"] == "user"][-1]
        assert isinstance(user_msg["content"], list)
        assert user_msg["content"][0] == {"type": "text", "text": "看这张图"}
        assert user_msg["content"][1] == {"type": "image_url", "image_url": {"url": imgs[0]}}

    def test_no_images_keeps_str(self, tmp_path, monkeypatch):
        agent = _mk_agent(tmp_path, monkeypatch)
        llm = Mock()
        llm.chat_stream = Mock(side_effect=lambda messages, tools=None: iter([]))
        llm.last_usage = None
        agent.llm = llm
        agent.chat("纯文本")
        user_msg = [m for m in agent.messages if m["role"] == "user"][-1]
        assert user_msg["content"] == "纯文本"

    def test_non_vision_model_rejects_images(self, tmp_path, monkeypatch):
        """非视觉模型带图 → 立即友好报错（而非等 DeepSeek 400）。"""
        from luna_agent.engine.llm import LLMConfig, LLMClient
        from luna_agent.teaching.agent import TeachingAgent

        agent = TeachingAgent(
            project_root=str(tmp_path / "proj2"),
            config_path=str(tmp_path / "nonexistent.yaml"),
            fresh=True,
        )
        llm = LLMClient(LLMConfig(model="deepseek-chat"))
        llm.chat_stream = Mock(side_effect=lambda messages, tools=None: iter([]))
        llm.last_usage = None
        agent.llm = llm
        with pytest.raises(ValueError, match="不支持图片"):
            agent.chat("看图", images=["data:image/png;base64,AAAA"])
        # 消息未污染历史
        assert not any(m.get("role") == "user" for m in agent.messages)


class TestLegacyImageStrip:
    def test_strip_old_images_keeps_recent_vision_model(self, tmp_path, monkeypatch):
        from luna_agent.engine.llm import LLMConfig, LLMClient

        msgs = [
            {"role": "user", "content": [{"type": "text", "text": f"图{i}"},
                                         {"type": "image_url", "image_url": {"url": f"u{i}"}}]}
            for i in range(6)
        ] + [{"role": "assistant", "content": "ok"}]
        agent = _mk_agent(tmp_path, monkeypatch)
        agent.llm = LLMClient(LLMConfig(model="deepseek-v4-flash-vision-exp"))
        stripped = agent._strip_old_images(msgs)
        kept = sum(
            1 for m in stripped
            if isinstance(m["content"], list)
            and any(p.get("type") == "image_url" for p in m["content"])
        )
        # 6 条 user 含图，仅最近 4 条保留图片 part
        assert kept == 4
        # 较早的图被降级为 [图片] 文本占位
        first = stripped[0]
        assert first["content"][1] == {"type": "text", "text": "[图片]"}

    def test_strip_all_images_non_vision_model(self, tmp_path, monkeypatch):
        """非视觉模型：全部图片降级（防切回文本模型后历史图 400）。"""
        from luna_agent.engine.llm import LLMConfig, LLMClient

        msgs = [
            {"role": "user", "content": [{"type": "text", "text": "x"},
                                         {"type": "image_url", "image_url": {"url": "u"}}]}
        ]
        agent = _mk_agent(tmp_path, monkeypatch)
        agent.llm = LLMClient(LLMConfig(model="deepseek-chat"))
        stripped = agent._strip_old_images(msgs)
        assert stripped[0]["content"][1] == {"type": "text", "text": "[图片]"}

    def test_invalid_image_data_url_degraded_even_recent(self, tmp_path, monkeypatch):
        """v2.26：无效图（魔数校验失败，历史遗留坏图）即使最近也降级——防每轮重发 400。"""
        import base64

        from luna_agent.engine.llm import LLMConfig, LLMClient

        bad = base64.b64encode(b"\x00\x00\x00").decode()  # 3 字节假图
        msgs = [
            {"role": "user", "content": [{"type": "text", "text": "看图"},
                                         {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{bad}"}}]}
        ]
        agent = _mk_agent(tmp_path, monkeypatch)
        agent.llm = LLMClient(LLMConfig(model="deepseek-v4-flash-vision-exp"))
        stripped = agent._strip_old_images(msgs)
        content = stripped[0]["content"]
        assert content[1] == {"type": "text", "text": "[图片]"}, "无效图未降级"

    def test_valid_image_data_url_kept_recent(self, tmp_path, monkeypatch):
        """有效图（PNG 魔数正确）最近消息保留。"""
        import base64

        from luna_agent.engine.llm import LLMConfig, LLMClient

        good = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20).decode()
        msgs = [
            {"role": "user", "content": [{"type": "text", "text": "看图"},
                                         {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{good}"}}]}
        ]
        agent = _mk_agent(tmp_path, monkeypatch)
        agent.llm = LLMClient(LLMConfig(model="deepseek-v4-flash-vision-exp"))
        stripped = agent._strip_old_images(msgs)
        assert stripped[0]["content"][1]["type"] == "image_url", "有效图被误降级"


class TestImageUrlValidation:
    def test_valid_png(self):
        import base64

        good = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8).decode()
        assert msg_mod.is_valid_image_url(f"data:image/png;base64,{good}") is True

    def test_invalid_png(self):
        assert msg_mod.is_valid_image_url("data:image/png;base64,AAAA") is False

    def test_garbage_base64(self):
        assert msg_mod.is_valid_image_url("data:image/png;base64,!!!not-base64!!!") is False

    def test_non_data_url_passthrough(self):
        assert msg_mod.is_valid_image_url("u1") is True
        assert msg_mod.is_valid_image_url("") is False
        assert msg_mod.is_valid_image_url(None) is False


class TestContentText:
    def test_list_with_image(self):
        content = [{"type": "text", "text": "问题"}, {"type": "image_url", "image_url": {"url": "x"}}]
        assert msg_mod.content_text(content) == "问题\n[图片]"

    def test_str_passthrough(self):
        assert msg_mod.strip_legacy_images("纯文本", keep_image=False) == "纯文本"
