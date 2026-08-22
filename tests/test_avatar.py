"""用户头像接口测试（v2.26）：上传校验 / 用户隔离 / GET 链路。"""

import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luna_agent.engine.uploads import _is_valid_image

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 60


def _mk_server(monkeypatch, tmp_path):
    import luna_agent.server as server_mod

    server_mod._AVATARS_DIR = tmp_path / "avatars"
    server_mod._AVATARS_DIR.mkdir(parents=True, exist_ok=True)
    return server_mod


class TestAvatarEndpoint:
    def test_set_and_get(self, tmp_path, monkeypatch):
        server_mod = _mk_server(monkeypatch, tmp_path)
        monkeypatch.setattr(server_mod, "_request_user", _ctx("alice"))
        from fastapi import UploadFile
        from starlette.datastructures import Headers

        f = UploadFile(file=io.BytesIO(PNG), filename="a.png", headers=Headers({}))
        import asyncio

        resp = asyncio.run(server_mod.set_avatar(f))
        assert resp["ok"] and resp["url"].startswith("/data/avatars/alice.png?v=")
        assert (tmp_path / "avatars" / "alice.png").is_file()

        g = server_mod.get_avatar()
        assert g["ok"] and g["url"] and "alice.png" in g["url"]

    def test_user_isolation(self, tmp_path, monkeypatch):
        """alice 上传后 bob 的 GET 应返回 null（按用户隔离）。"""
        server_mod = _mk_server(monkeypatch, tmp_path)
        monkeypatch.setattr(server_mod, "_request_user", _ctx("alice"))
        from fastapi import UploadFile
        from starlette.datastructures import Headers

        f = UploadFile(file=io.BytesIO(PNG), filename="a.png", headers=Headers({}))
        import asyncio

        asyncio.run(server_mod.set_avatar(f))
        monkeypatch.setattr(server_mod, "_request_user", _ctx("bob"))
        g = server_mod.get_avatar()
        assert g["ok"] and g["url"] is None

    def test_invalid_image_rejected(self, tmp_path, monkeypatch):
        server_mod = _mk_server(monkeypatch, tmp_path)
        monkeypatch.setattr(server_mod, "_request_user", _ctx("carol"))
        from fastapi import UploadFile
        from starlette.datastructures import Headers

        f = UploadFile(file=io.BytesIO(b"not an image"), filename="a.png", headers=Headers({}))
        import asyncio

        resp = asyncio.run(server_mod.set_avatar(f))
        assert not resp["ok"] and "无效" in resp["error"]

    def test_non_image_ext_rejected(self, tmp_path, monkeypatch):
        server_mod = _mk_server(monkeypatch, tmp_path)
        monkeypatch.setattr(server_mod, "_request_user", _ctx("dave"))
        from fastapi import UploadFile
        from starlette.datastructures import Headers

        f = UploadFile(file=io.BytesIO(PNG), filename="a.docx", headers=Headers({}))
        import asyncio

        resp = asyncio.run(server_mod.set_avatar(f))
        assert not resp["ok"] and "PNG/JPG" in resp["error"]

    def test_jpg_converted_to_png(self, tmp_path, monkeypatch):
        """JPG 上传 → 归一为 PNG 落盘（文件名统一 {uid}.png）。"""
        try:
            from PIL import Image
        except ImportError:
            pytest.skip("Pillow 未安装")
        server_mod = _mk_server(monkeypatch, tmp_path)
        monkeypatch.setattr(server_mod, "_request_user", _ctx("eve"))
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), (200, 30, 30)).save(buf, format="JPEG")
        from fastapi import UploadFile
        from starlette.datastructures import Headers

        f = UploadFile(file=io.BytesIO(buf.getvalue()), filename="a.jpg", headers=Headers({}))
        import asyncio

        resp = asyncio.run(server_mod.set_avatar(f))
        assert resp["ok"] and resp["url"].startswith("/data/avatars/eve.png?v=")
        assert (tmp_path / "avatars" / "eve.png").is_file()


def _ctx(uid: str):
    import contextvars

    c = contextvars.ContextVar("t", default="")
    c.set(uid)
    return c
