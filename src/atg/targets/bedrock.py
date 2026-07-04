"""Amazon Bedrock target via the Converse / ConverseStream APIs (design §8).

Uses boto3 (sync) bridged onto the event loop: unary calls run in a worker
thread, and ConverseStream's sync event stream is pumped through an asyncio
queue. Credentials come from the user's resolved AWS material (AwsProfile /
AwsAssumeRole providers put keys in Credentials.extra) or the default boto3
chain when the user carries no credentials — so each tenant can be a different
AWS profile. Requires the ``atg[aws]`` extra.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterable
from typing import Any

from atg.targets.base import BaseTarget, InvokeResult, Session
from atg.targets.events import AgentEvent, TextDelta, ToolCallStarted, TurnCompleted
from atg.users.user import User


def _require_boto3():
    try:
        import boto3  # type: ignore[import-not-found]
    except ImportError as e:
        raise RuntimeError(
            "the bedrock target requires boto3 — install with: pip install 'atg[aws]'"
        ) from e
    return boto3


async def _aiter_in_thread(make_iter: Callable[[], Iterable[Any]]) -> AsyncIterator[Any]:
    """Iterate a sync iterable in a worker thread, yielding items on the loop."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    def pump() -> None:
        try:
            for item in make_iter():
                loop.call_soon_threadsafe(queue.put_nowait, ("item", item))
            loop.call_soon_threadsafe(queue.put_nowait, ("end", None))
        except Exception as e:  # delivered to the consumer
            loop.call_soon_threadsafe(queue.put_nowait, ("error", e))

    threading.Thread(target=pump, daemon=True).start()
    while True:
        kind, item = await queue.get()
        if kind == "end":
            return
        if kind == "error":
            raise item
        yield item


class BedrockSession(Session):
    def __init__(self, target: BedrockTarget, user: User):
        super().__init__()
        self._target = target
        self._user = user

    async def _stream(self, text: str) -> AsyncIterator[AgentEvent]:
        messages = [
            {"role": m["role"], "content": [{"text": m["content"]}]}
            for m in self.transcript
        ]
        async for event in self._target.stream_converse(messages, self._user):
            yield event


class BedrockTarget(BaseTarget):
    supports_sessions = True

    def __init__(self, **config: Any):
        self._model: str = config["model"]
        self._region: str | None = config.get("region")
        self._system: str | None = config.get("system")
        # inference_config maps to Converse inferenceConfig (maxTokens, temperature, ...)
        self._inference: dict[str, Any] = config.get("inference_config",
                                                     {"maxTokens": 512})
        self._clients: dict[str, Any] = {}
        self._lock = threading.Lock()

    def _client_for(self, user: User, creds_extra: dict[str, Any]) -> Any:
        with self._lock:
            client = self._clients.get(user.id)
            if client is None:
                boto3 = _require_boto3()
                kwargs: dict[str, Any] = {
                    "region_name": creds_extra.get("aws_region") or self._region,
                }
                if creds_extra.get("aws_access_key_id"):
                    kwargs.update(
                        aws_access_key_id=creds_extra["aws_access_key_id"],
                        aws_secret_access_key=creds_extra["aws_secret_access_key"],
                        aws_session_token=creds_extra.get("aws_session_token"),
                    )
                client = boto3.client("bedrock-runtime", **kwargs)
                self._clients[user.id] = client
        return client

    async def _client(self, user: User) -> Any:
        creds = await user.resolve_credentials()
        return await asyncio.to_thread(self._client_for, user, creds.extra)

    def _request(self, messages: list[dict[str, Any]]) -> dict[str, Any]:
        request: dict[str, Any] = {
            "modelId": self._model,
            "messages": messages,
            "inferenceConfig": self._inference,
        }
        if self._system:
            request["system"] = [{"text": self._system}]
        return request

    async def stream_converse(self, messages: list[dict[str, Any]],
                              user: User) -> AsyncIterator[AgentEvent]:
        client = await self._client(user)
        request = self._request(messages)
        response = await asyncio.to_thread(client.converse_stream, **request)
        stop_reason: str | None = None
        usage: dict[str, int] | None = None
        async for event in _aiter_in_thread(lambda: response["stream"]):
            if "contentBlockDelta" in event:
                text = event["contentBlockDelta"].get("delta", {}).get("text")
                if text:
                    yield TextDelta(text=text)
            elif "contentBlockStart" in event:
                tool = event["contentBlockStart"].get("start", {}).get("toolUse")
                if tool:
                    yield ToolCallStarted(name=tool.get("name", ""))
            elif "messageStop" in event:
                stop_reason = event["messageStop"].get("stopReason")
            elif "metadata" in event and event["metadata"].get("usage"):
                usage = event["metadata"]["usage"]
        yield TurnCompleted(finish_reason=stop_reason, usage=usage)

    async def invoke(self, input: Any, *, user: User) -> InvokeResult:
        """Single-turn Converse call. ``input`` is the user prompt (string) or a
        full Converse-format messages list."""
        if isinstance(input, str):
            messages = [{"role": "user", "content": [{"text": input}]}]
        else:
            messages = input
        client = await self._client(user)
        start = time.perf_counter()
        try:
            response = await asyncio.to_thread(client.converse, **self._request(messages))
            latency = time.perf_counter() - start
            text = "".join(
                block.get("text", "")
                for block in response["output"]["message"]["content"]
            )
            return InvokeResult(ok=True, output=text, latency=latency)
        except Exception as e:
            return InvokeResult(ok=False, error=f"{type(e).__name__}: {e}",
                                latency=time.perf_counter() - start)

    async def open_session(self, *, user: User) -> Session:
        return BedrockSession(self, user)
