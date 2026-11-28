from types import SimpleNamespace

import pytest

from hozen.llm import BedrockProvider, RateLimited, completion_from_cli, short_model_name


def test_CLIの結果はキャッシュの読み書きも入力として数える():
    result = {
        "result": "ok",
        "stop_reason": "end_turn",
        "is_error": False,
        "usage": {
            "input_tokens": 2,
            "cache_creation_input_tokens": 2732,
            "cache_read_input_tokens": 10,
            "output_tokens": 977,
        },
        "modelUsage": {"claude-sonnet-5-5": {}},
    }
    c = completion_from_cli(result)
    assert (c.model_served, c.usage.input, c.usage.output, c.usage.cache_write) == ("claude-sonnet-5-5", 2744, 977, 0)


def test_Bedrockは推論プロファイルのIDで頼み_応えたモデルを料金表の名前に戻す():
    sent = {}

    def create(**kw):
        sent.update(kw)
        usage = SimpleNamespace(
            input_tokens=5, output_tokens=2, cache_read_input_tokens=0, cache_creation_input_tokens=0
        )
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text="ok")], model=kw["model"], usage=usage, stop_reason="end_turn"
        )

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    c = BedrockProvider(client).complete("claude-haiku-4-5", [{"role": "user", "content": "hi"}])
    assert sent["model"] == "global.anthropic.claude-haiku-4-5-20251001-v1:0"
    assert c.model_served == "claude-haiku-4-5"
    assert short_model_name("global.anthropic.claude-sonnet-4-6") == "claude-sonnet-4-6"


def test_利用の上限の429はほかの誤りと分けて止める():
    result = {"is_error": True, "api_error_status": 429, "result": "You've hit your weekly limit", "modelUsage": {}}
    with pytest.raises(RateLimited, match="weekly limit"):
        completion_from_cli(result)
