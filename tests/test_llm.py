"""LLM 后端抽象测试 — Route 解析 / 覆盖优先级 / chat 聚合 / tools 能力标志。"""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import luna_agent.core.llm as llm_mod  # noqa: E402
from luna_agent.core.llm import LLMClient, LLMConfig, _build_chat_request  # noqa: E402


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

    def __init__(self, api_key=None, base_url=None, chunks=()):
        self.api_key = api_key
        self.base_url = base_url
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
