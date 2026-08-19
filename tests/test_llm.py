"""LLM 后端抽象测试 — Route 解析 / 覆盖优先级 / chat 聚合 / tools 能力标志。"""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from openai import APIConnectionError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.engine.llm as llm_mod  # noqa: E402
from luna_agent.engine.llm import LLMClient, LLMConfig, _build_chat_request  # noqa: E402


class FakeCompletions:
    def __init__(self, chunks):
        self._chunks = chunks
        self.last_kwargs = {}

    def create(self, **kwargs):
        self.last_kwargs = kwargs
        return self._chunks


class FakeChat:
    def __init__(self, chunks):
        self.completions = FakeCompletions(chunks)


class FakeOpenAI:
    instances = []

    def __init__(self, api_key=None, base_url=None, chunks=(), timeout=None):
        self.api_key = api_key
        self.base_url = base_url
        self.timeout = timeout
        self.chat = FakeChat(chunks)
        FakeOpenAI.instances.append(self)


def _text_chunk(text):
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=SimpleNamespace(content=text, tool_calls=None))]
    )


def _empty_chunk():
    return SimpleNamespace(choices=[])


@pytest.fixture(autouse=True)
def fake_openai(monkeypatch):
    FakeOpenAI.instances.clear()
    monkeypatch.setattr(llm_mod, "OpenAI", FakeOpenAI)
    yield


class TestRoutePresets:
    @pytest.mark.parametrize(
        "provider,base_url,model,env",
        [
            ("deepseek", "https://api.deepseek.com", "deepseek-chat", "DEEPSEEK_API_KEY"),
            ("kimi", "https://api.moonshot.cn/v1", "moonshot-v1-8k", "MOONSHOT_API_KEY"),
            ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus", "DASHSCOPE_API_KEY"),
            ("glm", "https://open.bigmodel.cn/api/paas/v4", "glm-4-plus", "ZHIPUAI_API_KEY"),
            ("minimax", "https://api.minimax.io/v1", "MiniMax-Text-01", "MINIMAX_API_KEY"),
            ("openai", "https://api.openai.com/v1", "gpt-4o-mini", "OPENAI_API_KEY"),
            ("volcengine", "https://ark.cn-beijing.volces.com/api/v3", "doubao-seed-2-1-pro-260628", "ARK_API_KEY"),
        ],
    )
    def test_preset_resolves(self, provider, base_url, model, env):
        route = LLMConfig(provider=provider).resolve_route()
        assert route.base_url == base_url
        assert route.model == model
        assert route.api_key_env == env
        assert route.supports_tools is True

    def test_unknown_provider_falls_back_deepseek(self):
        route = LLMConfig(provider="not-exist").resolve_route()
        assert route.id == "deepseek"
        assert route.model == "deepseek-chat"

    def test_usage_in_stream_flag_preserved_on_resolve(self):
        """契约：resolve_route 重建 Route 必须透传 usage_in_stream（否则计量参数丢失）。"""
        assert LLMConfig(provider="deepseek").resolve_route().usage_in_stream is True
        assert LLMConfig(provider="kimi").resolve_route().usage_in_stream is False

    def test_context_tokens_preset_and_override(self):
        """契约：resolve_route 透传 context_tokens；显式配置优先（历史压缩上限的依据）。"""
        assert LLMConfig().resolve_route().context_tokens == 1_000_000
        assert LLMConfig(provider="kimi").resolve_route().context_tokens == 8_000
        assert LLMConfig(provider="qwen").resolve_route().context_tokens == 128_000
        assert LLMConfig(provider="deepseek", context_tokens=64_000).resolve_route().context_tokens == 64_000


class TestOverrides:
    def test_explicit_base_url_model_env_win(self):
        cfg = LLMConfig(
            provider="kimi",
            base_url="http://localhost:9999/v1",
            model="custom-model",
            api_key_env="CUSTOM_KEY_ENV",
        )
        route = cfg.resolve_route()
        assert route.base_url == "http://localhost:9999/v1"
        assert route.model == "custom-model"
        assert route.api_key_env == "CUSTOM_KEY_ENV"


class TestApiKey:
    def test_explicit_key_wins_over_env(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "env-key")
        cfg = LLMConfig(api_key="explicit-key")
        assert cfg.effective_api_key() == "explicit-key"

    def test_env_var_read(self, monkeypatch):
        monkeypatch.setenv("MOONSHOT_API_KEY", "moonshot-key")
        assert LLMConfig(provider="kimi").effective_api_key() == "moonshot-key"

    def test_missing_key_raises(self, monkeypatch):
        monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
        client = LLMClient(LLMConfig())
        with pytest.raises(RuntimeError, match="缺少 API Key"):
            client.chat_stream([{"role": "user", "content": "hi"}])

    def test_set_api_key_resets_client(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "old-key")
        client = LLMClient(LLMConfig())
        client._ensure_client()
        first = client._client
        client.set_api_key("new-key")
        assert client._client is None
        assert client._client is not first


class TestChat:
    def test_chat_aggregates_text(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
        monkeypatch.setattr(
            llm_mod, "OpenAI",
            lambda **kw: FakeOpenAI(chunks=[_text_chunk("你"), _text_chunk("好"), _empty_chunk(), _text_chunk("!")], **kw),
        )
        client = LLMClient(LLMConfig())
        assert client.chat([{"role": "user", "content": "hi"}]) == "你好!"

    def test_chat_tools_response_returns_empty(self, monkeypatch):
        """契约：chat() 仅聚合文本，tool_calls 响应返回空串（调用方不应传 tools）。"""
        monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
        tc_chunk = SimpleNamespace(choices=[SimpleNamespace(
            delta=SimpleNamespace(content=None, tool_calls=[{"id": "1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]),
        )])
        monkeypatch.setattr(llm_mod, "OpenAI", lambda **kw: FakeOpenAI(chunks=[tc_chunk], **kw))
        client = LLMClient(LLMConfig())
        assert client.chat([{"role": "user", "content": "hi"}], tools=[{"type": "function"}]) == ""

    def test_chat_stream_passes_request_kwargs(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
        fake = FakeOpenAI(chunks=[_text_chunk("x")])
        monkeypatch.setattr(llm_mod, "OpenAI", lambda **kw: fake)
        client = LLMClient(LLMConfig(temperature=0.1, max_tokens=100))
        list(client.chat_stream([{"role": "user", "content": "hi"}]))
        kwargs = fake.chat.completions.last_kwargs
        assert kwargs["temperature"] == 0.1
        assert kwargs["max_tokens"] == 100
        assert kwargs["stream"] is True


class TestToolsCapability:
    def test_tools_stripped_when_unsupported(self, monkeypatch):
        monkeypatch.setattr(llm_mod, "_PRESET_ROUTES", {
            "deepseek": llm_mod._PRESET_ROUTES["deepseek"],
            "notools": llm_mod.Route("notools", "http://x/v1", "m", "ENV", supports_tools=False),
        })
        cfg = LLMConfig(provider="notools")
        kwargs = _build_chat_request(cfg, [{"role": "user", "content": "hi"}], tools=[{"type": "function"}])
        assert "tools" not in kwargs

    def test_tools_included_when_supported(self):
        kwargs = _build_chat_request(LLMConfig(), [{"role": "user", "content": "hi"}], tools=[{"type": "function"}])
        assert kwargs["tools"] == [{"type": "function"}]

    def test_extra_merged_last(self):
        cfg = LLMConfig(extra={"extra_field": 1, "max_tokens": 999})
        kwargs = _build_chat_request(cfg, [], None)
        assert kwargs["extra_field"] == 1
        assert kwargs["max_tokens"] == 999


class TestThinkingMode:
    """思考模式按模型分工（2026-08-14 终态）：

    - deepseek-chat：无思考模式（快·默认）
    - deepseek-v4-*：始终思考（provider 默认），不发送任何开关参数。
      实测 chat_template_kwargs disabled 对 v4 无效（仍输出 reasoning_content），
      故不做"逃生门"——要快就切 chat，要深就切 v4。
    """

    def test_chat_model_no_thinking_kwargs(self):
        kwargs = _build_chat_request(LLMConfig(), [], None)
        assert "extra_body" not in kwargs
        assert kwargs["max_tokens"] == 8192

    def test_v4_no_thinking_kwargs(self):
        for model in ("deepseek-v4-pro", "deepseek-v4-flash"):
            kwargs = _build_chat_request(LLMConfig(model=model), [], None)
            assert "extra_body" not in kwargs  # v4 默认思考，不传禁用参数

    def test_non_deepseek_provider_unaffected(self):
        kwargs = _build_chat_request(LLMConfig(provider="kimi"), [], None)
        assert "extra_body" not in kwargs

    def test_extra_still_mergeable(self):
        cfg = LLMConfig(model="deepseek-v4-pro", extra={"extra_body": {"custom": 1}})
        kwargs = _build_chat_request(cfg, [], None)
        assert kwargs["extra_body"] == {"custom": 1}


class TestUsageMetering:
    """流量计量（v2.7）：usage chunk 提取 + usage_callback 上报 + include_usage 参数。"""

    def test_usage_callback_receives_record(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
        usage_chunk = SimpleNamespace(
            choices=[],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )
        monkeypatch.setattr(
            llm_mod, "OpenAI",
            lambda **kw: FakeOpenAI(chunks=[_text_chunk("你"), usage_chunk], **kw),
        )
        client = LLMClient(LLMConfig())
        got = []
        client.usage_callback = got.append
        list(client.chat_stream([{"role": "user", "content": "hi"}]))
        assert len(got) == 1
        rec = got[0]
        assert rec.provider == "deepseek"
        assert rec.model == "deepseek-chat"
        assert rec.request_type == "chat_stream"
        assert rec.prompt_tokens == 10
        assert rec.completion_tokens == 5
        assert rec.total_tokens == 15

    def test_usage_callback_reported_without_usage_chunk(self, monkeypatch):
        """无 usage 上报（provider 不支持）也记一条请求，tokens=0，保证请求计数完整。"""
        monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
        monkeypatch.setattr(llm_mod, "OpenAI", lambda **kw: FakeOpenAI(chunks=[_text_chunk("x")], **kw))
        client = LLMClient(LLMConfig())
        got = []
        client.usage_callback = got.append
        list(client.chat_stream([{"role": "user", "content": "hi"}]))
        assert len(got) == 1
        assert got[0].total_tokens == 0

    def test_usage_callback_on_aborted_stream(self, monkeypatch):
        """流被提前关闭（停止按钮取消）也触发上报（finally 语义）。"""
        monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
        monkeypatch.setattr(llm_mod, "OpenAI", lambda **kw: FakeOpenAI(chunks=[_text_chunk("x")], **kw))
        client = LLMClient(LLMConfig())
        got = []
        client.usage_callback = got.append
        gen = client.chat_stream([{"role": "user", "content": "hi"}])
        next(gen)  # 消费一个 chunk 后中断
        gen.close()
        assert len(got) == 1

    def test_include_usage_sent_for_supported(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
        fake = FakeOpenAI(chunks=[_text_chunk("x")])
        monkeypatch.setattr(llm_mod, "OpenAI", lambda **kw: fake)
        client = LLMClient(LLMConfig())
        list(client.chat_stream([{"role": "user", "content": "hi"}]))
        assert fake.chat.completions.last_kwargs["stream_options"] == {"include_usage": True}

    def test_no_stream_options_for_unsupported(self, monkeypatch):
        """未验证支持 include_usage 的 provider 不发该参数，避免 400。"""
        monkeypatch.setenv("MOONSHOT_API_KEY", "k")
        fake = FakeOpenAI(chunks=[_text_chunk("x")])
        monkeypatch.setattr(llm_mod, "OpenAI", lambda **kw: fake)
        client = LLMClient(LLMConfig(provider="kimi"))
        list(client.chat_stream([{"role": "user", "content": "hi"}]))
        assert "stream_options" not in fake.chat.completions.last_kwargs


class _FlakyOpenAI:
    """create() 前 N 次抛 APIConnectionError，之后返回 chunks。"""

    def __init__(self, fail_times, chunks):
        self.calls = 0
        self.fail_times = fail_times
        self.chunks = chunks

    def create(self, **kwargs):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise APIConnectionError(request=httpx.Request("POST", "https://api.deepseek.com"))
        return self.chunks


class TestConnectRetry:
    """连接类失败自动重试（无输出阶段重试安全）；流中途失败不重试。"""

    @pytest.fixture(autouse=True)
    def _setup(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
        monkeypatch.setattr(llm_mod.time, "sleep", lambda _s: None)  # 免等重试退避

    def test_retries_then_succeeds(self, monkeypatch):
        fake = _FlakyOpenAI(fail_times=1, chunks=[_text_chunk("ok")])
        monkeypatch.setattr(llm_mod, "OpenAI", lambda **kw: SimpleNamespace(chat=SimpleNamespace(completions=fake)))
        client = LLMClient(LLMConfig())
        assert client.chat([{"role": "user", "content": "hi"}]) == "ok"
        assert fake.calls == 2  # 第一次失败，重试成功

    def test_exhausted_retries_raise(self, monkeypatch):
        fake = _FlakyOpenAI(fail_times=2, chunks=[_text_chunk("ok")])
        monkeypatch.setattr(llm_mod, "OpenAI", lambda **kw: SimpleNamespace(chat=SimpleNamespace(completions=fake)))
        client = LLMClient(LLMConfig())
        with pytest.raises(APIConnectionError):
            client.chat([{"role": "user", "content": "hi"}])
        assert fake.calls == 2  # 两次都失败，不再多试

    def test_no_retry_when_success_first(self, monkeypatch):
        fake = _FlakyOpenAI(fail_times=0, chunks=[_text_chunk("ok")])
        monkeypatch.setattr(llm_mod, "OpenAI", lambda **kw: SimpleNamespace(chat=SimpleNamespace(completions=fake)))
        client = LLMClient(LLMConfig())
        assert client.chat([{"role": "user", "content": "hi"}]) == "ok"
        assert fake.calls == 1
