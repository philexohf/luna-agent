"""LLM 后端抽象 — 基于 OpenAI 兼容接口，支持 DeepSeek / Kimi / 通义 / OpenAI。

复用 data_tools/shared/api_client.py 的 OpenAI 客户端模式，但扩展为：
  - provider 可配置（base_url + api_key + model 均可覆盖）
  - 支持原生 Function Calling（tools 参数），供 agent 主循环使用
  - 流式输出（供 CLI/Web 双端使用）

API Key 从环境变量读取，不硬编码。默认 DEEPSEEK_API_KEY。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from openai import OpenAI

DEFAULT_PROVIDERS: dict[str, dict[str, str]] = {
    "deepseek": {"base_url": "https://api.deepseek.com", "model": "deepseek-chat"},
    "kimi": {"base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k"},
    "qwen": {"base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus"},
    "openai": {"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
}


@dataclass
class LLMConfig:
    """LLM 后端配置。provider 为预设名，或直接覆盖 base_url/model/api_key。"""

    provider: str = "deepseek"
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    api_key_env: str | None = "DEEPSEEK_API_KEY"
    temperature: float = 0.4
    max_tokens: int = 2048
    extra: dict[str, Any] = field(default_factory=dict)

    def effective_base_url(self) -> str:
        if self.base_url:
            return self.base_url
        preset = DEFAULT_PROVIDERS.get(self.provider, DEFAULT_PROVIDERS["deepseek"])
        return preset["base_url"]

    def effective_model(self) -> str:
        if self.model:
            return self.model
        preset = DEFAULT_PROVIDERS.get(self.provider, DEFAULT_PROVIDERS["deepseek"])
        return preset["model"]

    def effective_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        env_name = self.api_key_env or "DEEPSEEK_API_KEY"
        return os.environ.get(env_name, "")


class LLMClient:
    """轻封装：chat() 无工具流式对话；chat_with_tools() 支持 Function Calling。"""

    def __init__(self, config: LLMConfig | None = None):
        self.config = config or LLMConfig()
        self._client: OpenAI | None = None

    def _ensure_client(self) -> OpenAI:
        if self._client is None:
            api_key = self.config.effective_api_key()
            if not api_key:
                raise RuntimeError(
                    "缺少 API Key。设置环境变量 "
                    f"{self.config.api_key_env or 'DEEPSEEK_API_KEY'}，"
                    "或通过 --provider/--api-key 指定。"
                )
            self._client = OpenAI(api_key=api_key, base_url=self.config.effective_base_url())
        return self._client

    def set_api_key(self, api_key: str) -> None:
        """运行时更新 API Key（用户通过界面设置），重置已建客户端。"""
        api_key = (api_key or "").strip()
        if not api_key:
            raise ValueError("API Key 不能为空")
        self.config.api_key = api_key
        self._client = None

    def chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ):
        """流式对话。有 tools 时返回 (choice_delta, tool_calls 缓冲)，由调用方组合。"""
        kwargs: dict[str, Any] = {
            "model": self.config.effective_model(),
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = tools
        if self.config.extra:
            kwargs.update(self.config.extra)
        return self._ensure_client().chat.completions.create(**kwargs)
