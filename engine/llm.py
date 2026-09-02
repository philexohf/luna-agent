"""LLM 后端抽象 — 协议/端点分离（对齐 OpenCode 的 Route 设计）。

三区结构：
  Zone 1 Route    —— provider → 端点配置（base_url + 默认模型 + env var + 能力标志）
  Zone 2 Protocol —— OpenAI Chat 协议的请求构建（新增协议时在此扩展）
  Zone 3 Facade   —— LLMConfig / LLMClient 对外接口（调用方零改动）

支持 provider：deepseek / kimi / qwen / glm / minimax / openai（全部 OpenAI 兼容）。
新增 provider = 在 _PRESET_ROUTES 加一行，协议区与调用方零改动。

API Key 从环境变量读取，不硬编码。每个 provider 有专属 env var，
显式 api_key_env 配置优先（config.yaml 默认 DEEPSEEK_API_KEY）。
"""

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from openai import APIConnectionError, APITimeoutError, OpenAI

from .meter import UsageRecord

logger = logging.getLogger(__name__)

# 连接类失败的重试次数（仅发生在 create() 建立连接阶段——此时尚无任何输出，
# 重试安全；流中途的失败不重试，避免把半截输出再发一遍）。
_MAX_CONNECT_RETRIES = 2
_RETRY_BACKOFF = 1.0


# ═══════════════════════ Zone 1: Route（端点差异）═══════════════════════


@dataclass(frozen=True)
class Route:
    id: str
    base_url: str
    model: str
    api_key_env: str
    supports_tools: bool = True
    usage_in_stream: bool = False  # 流式响应是否支持 stream_options.include_usage（token 计量）
    context_tokens: int = 128_000  # 上下文窗口（token）：agent 据此推导历史压缩上限，可用 llm.context_tokens 覆盖
    api_key_optional: bool = False  # 本地服务（如 ollama）无需 API Key，空 Key 用占位符通过 SDK 校验


_PRESET_ROUTES: dict[str, Route] = {
    "deepseek": Route("deepseek", "https://api.deepseek.com", "deepseek-chat", "DEEPSEEK_API_KEY", usage_in_stream=True, context_tokens=1_000_000),
    "kimi": Route("kimi", "https://api.moonshot.cn/v1", "moonshot-v1-8k", "MOONSHOT_API_KEY", context_tokens=8_000),  # 预设 8k 模型；换 32k/128k 模型时同步覆盖
    "qwen": Route("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus", "DASHSCOPE_API_KEY", context_tokens=128_000),
    "glm": Route("glm", "https://open.bigmodel.cn/api/paas/v4", "glm-4-plus", "ZHIPUAI_API_KEY", context_tokens=128_000),
    "minimax": Route("minimax", "https://api.minimax.io/v1", "MiniMax-Text-01", "MINIMAX_API_KEY", context_tokens=128_000),  # 国际站；国内站 api.minimaxi.chat/v1 可用 base_url 显式覆盖
    "openai": Route("openai", "https://api.openai.com/v1", "gpt-4o-mini", "OPENAI_API_KEY", usage_in_stream=True, context_tokens=128_000),
    # 火山方舟（Ark，OpenAI 兼容 /api/v3）：模型可用 doubao-* 模型 ID 或接入点 ID（ep-*）；
    # usage_in_stream 保守关闭（Ark 对 stream_options.include_usage 支持不稳定——计量降级 0 token，请求计数正常）
    "volcengine": Route("volcengine", "https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-2-1-pro-260628", "ARK_API_KEY", context_tokens=256_000),
    # 本地 Ollama（OpenAI 兼容 /v1）：默认走 127.0.0.1:11434，无需 API Key；
    # 模型随 `ollama pull` 动态增加；context_tokens 对齐服务端 OLLAMA_CONTEXT_LENGTH=16384（2026-09-01 实测：
    # 4096 窗口下角色设定在 prompt 开头先被截断导致模型失忆；16K 窗口 7.5GB 显存、8B 人设稳定）——
    # 若再提升需同步改服务端 OLLAMA_CONTEXT_LENGTH 与本预设
    "ollama": Route("ollama", "http://127.0.0.1:11434/v1", "qwen3:8b", "OLLAMA_API_KEY", context_tokens=16384, api_key_optional=True),
}

# 多模型 provider 的预设模型目录（(model_id, 显示标签)）——快速切换菜单展开多条目。
# deepseek 三模型：chat（经典快·默认）/ v4-flash（快·省）/ v4-pro（强·支持思考开关），
# 均 1M 上下文、支持工具调用（api-docs.deepseek.com）。
_PRESET_MODELS: dict[str, tuple[tuple[str, str], ...]] = {
    "deepseek": (
        ("deepseek-chat", "chat（快·默认）"),
        ("deepseek-v4-flash", "v4-flash（快·省）"),
        ("deepseek-v4-pro", "v4-pro（强）"),
        ("deepseek-v4-flash-vision-exp", "V4-Flash 视觉（实验·可识图）"),
    ),
    "volcengine": (
        ("doubao-seed-2-1-pro-260628", "豆包Seed2.1 Pro（思考·256K）"),
        ("doubao-seed-1-6-250615", "豆包Seed1.6（思考·256K）"),
        ("doubao-1-5-pro-32k-250115", "豆包1.5 Pro（32K）"),
        ("doubao-1-5-pro-256k-250115", "豆包1.5 Pro（256K）"),
        ("doubao-1-5-lite-32k-250115", "豆包1.5 Lite（32K）"),
    ),
    "ollama": (
        ("qwen3:8b", "Qwen3 8B（本地·默认）"),
    ),
}


_warned_providers: set[str] = set()


# ═══════════════════ Zone 2: Protocol（请求构建）═════════════════════════


def _build_chat_request(
    config: "LLMConfig",
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """OpenAI Chat 协议请求体。不支持 tools 的模型自动剥离 tools 走纯文本。"""
    route = config.resolve_route()
    kwargs: dict[str, Any] = {
        "model": route.model,
        "messages": messages,
        "temperature": config.temperature,
        "max_tokens": config.max_tokens,
        "stream": True,
    }
    if tools and route.supports_tools:
        kwargs["tools"] = tools
    if route.usage_in_stream:
        kwargs["stream_options"] = {"include_usage": True}  # 流末尾带 usage chunk（token 计量）
    if config.extra:
        kwargs.update(config.extra)
    return kwargs


# ═══════════════════ Zone 3: Facade（对外接口不变）═══════════════════════


@dataclass
class LLMConfig:
    """LLM 后端配置。provider 为预设名，或直接覆盖 base_url/model/api_key。"""

    provider: str = "deepseek"
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    api_key_env: str | None = None
    temperature: float = 0.4
    max_tokens: int = 8192
    timeout: float = 120.0
    context_tokens: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def resolve_route(self) -> Route:
        """显式配置覆盖 preset 后得到生效 Route；未知 provider 回退 deepseek（仅警告一次）。"""
        preset = _PRESET_ROUTES.get(self.provider)
        if preset is None:
            if self.provider not in _warned_providers:
                _warned_providers.add(self.provider)
                logger.warning("未知 provider %r，回退 deepseek", self.provider)
            preset = _PRESET_ROUTES["deepseek"]
        return Route(
            id=preset.id,
            base_url=self.base_url or preset.base_url,
            model=self.model or preset.model,
            api_key_env=self.api_key_env or preset.api_key_env,
            supports_tools=preset.supports_tools,
            usage_in_stream=preset.usage_in_stream,
            context_tokens=self.context_tokens or preset.context_tokens,
            api_key_optional=preset.api_key_optional,
        )

    def effective_base_url(self) -> str:
        return self.resolve_route().base_url

    def effective_model(self) -> str:
        return self.resolve_route().model

    def effective_api_key(self) -> str:
        if self.api_key:
            return self.api_key
        return os.environ.get(self.resolve_route().api_key_env, "")


class LLMClient:
    """轻封装：chat() 非流式对话；chat_stream() 流式（支持 Function Calling）。"""

    def __init__(self, config: LLMConfig | None = None):
        self.config = config or LLMConfig()
        self._client: OpenAI | None = None
        self.usage_callback: Callable[[UsageRecord], None] | None = None  # 流量计量：agent 层挂 Meter.record
        self.last_usage: UsageRecord | None = None  # 上次请求实测用量（provider usage 上报），压缩触发依据

    def _ensure_client(self) -> OpenAI:
        if self._client is None:
            route = self.config.resolve_route()
            api_key = self.config.effective_api_key()
            if not api_key and not route.api_key_optional:
                raise RuntimeError(
                    "缺少 API Key。设置环境变量 "
                    f"{route.api_key_env}，"
                    "或通过 --provider/--api-key 指定。"
                )
            if not api_key:
                api_key = route.id  # 免 Key 本地服务（如 ollama）无需真实密钥，占位通过 openai SDK 非空校验
            self._client = OpenAI(
                api_key=api_key,
                base_url=self.config.effective_base_url(),
                timeout=self.config.timeout,
            )
        return self._client

    def set_api_key(self, api_key: str) -> None:
        """运行时更新 API Key（用户通过界面设置），重置已建客户端。"""
        api_key = (api_key or "").strip()
        if not api_key:
            raise ValueError("API Key 不能为空")
        self.config.api_key = api_key
        self._invalidate_client()

    def _invalidate_client(self) -> None:
        """丢弃缓存的 OpenAI 客户端（base_url/api_key 变化后须调用，否则新端点不生效）。"""
        self._client = None

    def chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
    ):
        """流式对话，返回 OpenAI 流对象。调用方迭代 chunk，自行组合 delta.content / delta.tool_calls。

        内部经 _wrap_stream 包装：流结束（含取消）时提取 usage chunk 上报 usage_callback。
        连接类失败（网络抖动/API 间歇性不可达）在建立连接阶段自动重试——此时尚无输出，
        重试安全；流中途失败不重试（避免把半截输出再发一遍）。

        model（v2.26 aux 路由）：per-call 模型覆盖（后台任务如压缩/画像用弱模型省钱）；
        None 时用 route 模型。
        """
        kwargs = _build_chat_request(self.config, messages, tools)
        if model:
            kwargs["model"] = model
        client = self._ensure_client()
        for attempt in range(1, _MAX_CONNECT_RETRIES + 1):
            try:
                stream = client.chat.completions.create(**kwargs)
                return self._wrap_stream(stream, request_type="chat_stream")
            except (APIConnectionError, APITimeoutError) as e:
                if attempt >= _MAX_CONNECT_RETRIES:
                    raise
                logger.warning("LLM 连接失败（第 %d/%d 次），%.1fs 后重试: %s",
                               attempt, _MAX_CONNECT_RETRIES, _RETRY_BACKOFF, e)
                time.sleep(_RETRY_BACKOFF)

    def _wrap_stream(self, stream, *, request_type: str):
        """包装底层流：透传 chunk，末尾提取 usage 上报计量（生成器 close 也触发）。

        同时记录请求耗时（阻塞排查依据——此前 LLM 请求延迟无任何日志记录）。
        """
        usage = None
        started = time.monotonic()
        try:
            for chunk in stream:
                if getattr(chunk, "usage", None):
                    usage = chunk.usage
                yield chunk
        finally:
            elapsed = time.monotonic() - started
            if elapsed >= 5.0:  # 只记慢请求，正常流式不被日志刷屏
                logger.info("LLM 请求耗时 %.1fs（%s，%s token）",
                            elapsed, request_type,
                            int(getattr(usage, "total_tokens", 0) or 0) if usage else 0)
            self._report_usage(usage, request_type)

    def _report_usage(self, usage, request_type: str) -> None:
        """流结束后上报用量记录；无 usage（provider 不支持或请求被取消）也记一条请求。"""
        route = self.config.resolve_route()
        record = UsageRecord(
            provider=route.id,
            model=route.model,
            request_type=request_type,
            prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0,
            completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0,
            total_tokens=int(getattr(usage, "total_tokens", 0) or 0) if usage else 0,
        )
        self.last_usage = record  # 实测 token 数（压缩触发依据，比字符启发式准确）
        if not self.usage_callback:
            return
        try:
            self.usage_callback(record)
        except Exception:  # noqa: BLE001 — 计量失败不阻断对话
            logger.warning("usage 上报失败（%s/%s）", route.id, request_type)

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
    ) -> str:
        """非流式对话（压缩器 / 画像合成用）：聚合流式文本为完整字符串。

        仅聚合文本内容；模型返回 tool_calls 时其结果不在此聚合（会得到空串）——
        调用方不应传 tools，需要工具调用请用 chat_stream()。
        model：per-call 模型覆盖（v2.26 aux 路由）。
        """
        parts: list[str] = []
        for chunk in self.chat_stream(messages, tools=tools, model=model):
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                parts.append(delta.content)
        return "".join(parts)
