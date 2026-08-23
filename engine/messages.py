"""消息内容辅助（v2.24 多模态）：统一处理纯文本与图文 parts 数组。

DeepSeek V4-Flash-Vision-Exp 等视觉模型在 user 消息中接受
[{"type":"text",...}, {"type":"image_url","image_url":{"url":...}}] 形式的 content。
本模块提供跨引擎与装配层复用的纯函数，避免各处置逻辑各自 str(content) 破坏数组。
"""

import base64
import re
from typing import Any

# OpenAI / Anthropic / Responses 三种协议的图片 part 类型（仅做内容识别用）
_IMAGE_PART_TYPES = {"image_url", "input_image", "image"}

# data URL 魔数校验（与 uploads._is_valid_image 同表）：无效图在发送前降级，
# 防止历史遗留坏图（魔数校验修复前入库）每轮重发触发 DeepSeek 400
_DATA_URL_PREFIX_RE = re.compile(r"^data:image/(png|jpeg|webp|gif);base64,")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPG_MAGIC = b"\xff\xd8\xff"
_GIF_MAGICS = (b"GIF87a", b"GIF89a")


def is_image_part(part: Any) -> bool:
    return isinstance(part, dict) and part.get("type") in _IMAGE_PART_TYPES


def is_valid_image_url(url: Any) -> bool:
    """校验 image_url part 的 data URL 是否真实有效（base64 解码 + 魔数）。

    非 data URL（外链等）无法本地校验——放行由模型侧判定；空/非字符串视为异常数据；
    声称 data URL 但 base64 非法字符/解码失败/魔数不符 → 无效。
    """
    if not isinstance(url, str) or not url:
        return False
    m = _DATA_URL_PREFIX_RE.match(url)
    if not m:
        return True  # 非 data URL（外链）不校验——放行由模型侧判定
    try:
        data = base64.b64decode(url[len(m.group(0)):], validate=True)
    except (ValueError, TypeError):
        return False
    if not data:
        return False
    ext = m.group(1)
    if ext == "png":
        return data.startswith(_PNG_MAGIC)
    if ext in ("jpg", "jpeg"):
        return data.startswith(_JPG_MAGIC)
    if ext == "gif":
        return data.startswith(_GIF_MAGICS)
    if ext == "webp":
        return data.startswith(b"RIFF") and data[8:12] == b"WEBP"
    return False


def has_image(content: Any) -> bool:
    """content 是否为含图片 part 的数组。"""
    return isinstance(content, list) and any(is_image_part(p) for p in content)


def content_text(content: Any) -> str:
    """从 message.content 抽取纯文本（str 或 parts 数组）。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for p in content:
            if not isinstance(p, dict):
                continue
            t = p.get("type")
            if t == "text":
                parts.append(p.get("text") or "")
            elif is_image_part(p):
                parts.append("[图片]")
            elif "text" in p:
                parts.append(str(p.get("text") or ""))
        return "\n".join(x for x in parts if x)
    return str(content) if content is not None else ""


def strip_legacy_images(content: Any, keep_image: bool) -> Any:
    """历史图片膨胀防护：keep_image=False 时把图片 part 降级为占位文本，保留文本部分。"""
    if not isinstance(content, list):
        return content
    if keep_image:
        return content
    return [
        p if not is_image_part(p) else {"type": "text", "text": "[图片]"}
        for p in content
    ]
