"""LLM の受け口 (gateledger の Provider)。

- ClaudeCLIProvider: Claude Code の `claude -p` を包む。AWS の鍵が来るまでの代わり。
- BedrockProvider: Amazon Bedrock (AnthropicBedrockMantle)。鍵が来たら差し替える口で、まだ一度も呼んでいない。
- recorded_embedding: Bedrock の埋め込み (問い文を引く時) も、LLM と同じ記録に 1 件の呼び出しとして残す。

どちらも料金表のモデル名 (claude-sonnet-5-5 など) で頼み、応えたモデルを同じ名前の形で返す。
金額は gateledger が料金表の単価で出す。Bedrock の global の口は一次の API と同額 (設計書 §5.2) なので、
ClaudeCLIProvider の記録の金額は「Bedrock で同じ呼び出しをしたら幾らか」の値になる。
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, ClassVar

from gateledger import AnthropicProvider, Completion, StageContext, Usage


class ClaudeCLIProvider:
    """`claude -p` を 1 回の呼び出しとして使う。

    - 道具・設定・MCP を全部切り、指示は --system-prompt で置き換える (Claude Code の指示文を混ぜない)。
    - 画像は stream-json の入力で、Messages API と同じ image ブロックのまま渡す。
      Read の道具で読ませると往復が 1 回増え、直接の API 呼び出しと費用が比べられなくなるため。
    - usage の読み方: CLI は依頼文をキャッシュに書くが、直接の 1 回の呼び出しではキャッシュは使われない。
      だからキャッシュの読み書きのトークンも input に足して記録する (Bedrock で同じ依頼を 1 回送った時の値)。
    - CLI の生の応答は raw_dir に 1 件 1 ファイルで残す (監査用)。
    """

    def __init__(self, *, raw_dir: Path | None = None, timeout: int = 600) -> None:
        self.raw_dir = raw_dir
        self.timeout = timeout

    def complete(self, model: str, messages: list[dict[str, Any]], *, system: str = "", **_: Any) -> Completion:
        lines = "".join(json.dumps({"type": "user", "message": m}) + "\n" for m in messages)
        cmd = [
            "claude",
            "-p",
            "--model",
            model,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            "--tools",
            "",
            "--setting-sources",
            "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--system-prompt",
            system or "You are a careful assistant.",
        ]
        with tempfile.TemporaryDirectory() as cwd:  # 作業場所の CLAUDE.md などを読ませない
            proc = subprocess.run(
                cmd, input=lines, capture_output=True, text=True, cwd=cwd, timeout=self.timeout, check=False
            )  # 終了コードより result の行を見る (下で理由つきで止める)
        events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        result = next((e for e in events if e.get("type") == "result"), None)
        if result is None:
            raise RuntimeError(f"claude -p が結果を返しませんでした (終了 {proc.returncode}): {proc.stderr[-500:]}")
        if self.raw_dir is not None:
            self.raw_dir.mkdir(parents=True, exist_ok=True)
            (self.raw_dir / f"{result['session_id']}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
        return completion_from_cli(result)


class CallBudget:
    """受け口を包み、呼び出しの数を数えて、上限を超える前に止める (claude -p の回数の上限を守る)。"""

    def __init__(self, inner: Any, limit: int) -> None:
        self.inner, self.limit, self.used = inner, limit, 0

    def complete(self, model: str, messages: list[dict[str, Any]], **kwargs: Any) -> Completion:
        if self.used >= self.limit:
            raise RuntimeError(f"claude -p の呼び出しが上限 {self.limit} 回に達しました")
        self.used += 1
        completion: Completion = self.inner.complete(model, messages, **kwargs)
        return completion


class RateLimited(RuntimeError):
    """claude -p が利用の上限 (HTTP 429) を返した。待つか枠が戻ってから、同じ命令で続きから回す。"""


def completion_from_cli(result: dict[str, Any]) -> Completion:
    """`claude -p` の result の行を Completion にする。応えたモデルが 2 つ以上なら、1 件の記録にできないので止める。"""
    if result.get("api_error_status") == 429:
        raise RateLimited(f"claude -p が利用の上限に当たりました: {result.get('result')!r}")
    if result.get("is_error"):
        raise RuntimeError(f"claude -p がエラーを返しました: {result.get('result')!r}")
    served = list(result["modelUsage"])
    if len(served) != 1:
        raise RuntimeError(f"1 回の呼び出しで応えたモデルが 1 つではありません: {served}")
    u = result["usage"]
    prompt = u["input_tokens"] + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0)
    return Completion(
        text=result["result"],
        model_served=served[0],
        usage=Usage(input=prompt, output=u["output_tokens"]),
        stop_reason=result.get("stop_reason"),
        raw=result,
    )


class BedrockProvider:
    """Amazon Bedrock の口 (`pip install hozen[bedrock]`)。認証と地域は AWS の既定のプロファイル・環境から読む。

    料金表の名前 (claude-sonnet-4-6 など) で頼み、global の推論プロファイルの ID に直して呼ぶ。
    応えたモデルは ID の頭 (global. / anthropic.) と尻 (-20251001-v1:0) を外して料金表の名前の形で返す。
    AnthropicBedrockMantle はこの 2 つの ID で 404 だったので、旧来の AnthropicBedrock (bedrock-runtime) を使う。
    サーバー側の振り替え (fallbacks) は Bedrock に無いので切る。
    """

    MODEL_IDS: ClassVar[dict[str, str]] = {
        "claude-sonnet-4-6": "global.anthropic.claude-sonnet-4-6",
        "claude-haiku-4-5": "global.anthropic.claude-haiku-4-5-20251001-v1:0",
    }

    def __init__(self, client: Any = None, *, region: str | None = None, max_tokens: int = 8_000) -> None:
        if client is None:
            from anthropic import AnthropicBedrock

            client = AnthropicBedrock(aws_region=region) if region else AnthropicBedrock()
        self._inner = AnthropicProvider(client, max_tokens=max_tokens, fallbacks=None)

    def complete(self, model: str, messages: list[dict[str, Any]], **kwargs: Any) -> Completion:
        c = self._inner.complete(self.MODEL_IDS.get(model, f"global.anthropic.{model}"), messages, **kwargs)
        return c.model_copy(update={"model_served": short_model_name(c.model_served)})


def short_model_name(model_id: str) -> str:
    """global.anthropic.claude-haiku-4-5-20251001-v1:0 -> claude-haiku-4-5"""
    name = re.sub(r"^(global|us|eu|apac|au|jp)\.", "", model_id).removeprefix("anthropic.")
    return re.sub(r"-\d{8}(-v\d+(:\d+)?)?$|-v\d+(:\d+)?$", "", name)


def image_block(png: bytes) -> dict[str, Any]:
    """Messages API の画像ブロック (PNG)。"""
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(png).decode()},
    }


@contextmanager
def recorded_embedding(ctx: StageContext, embedder: Any) -> Iterator[None]:
    """中で使った埋め込みのトークン (何回引いても合わせて) を、呼び出し 1 件として記録する (金額は料金表の単価)。

    トークンを数える埋め込み (hozen.search.BedrockEmbedder の tokens) だけが対象で、手元の埋め込みと、
    トークンを使わなかった時は記録しない。同じ埋め込みを別のスレッドと共有しない前提 (数え方が差分のため)。
    """
    before = getattr(embedder, "tokens", None)
    started = time.perf_counter()
    yield
    if before is not None and embedder.tokens > before:
        ctx.record_call(
            model=embedder.name,
            served=embedder.name,
            usage=Usage(input=embedder.tokens - before),
            latency_ms=round((time.perf_counter() - started) * 1000),
        )
