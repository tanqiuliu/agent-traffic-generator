import json

import httpx
import pytest

from atg.targets.http import HTTPTarget
from atg.targets.inprocess import InProcessTarget
from atg.targets.openai_chat import OpenAIChatTarget
from atg.users.providers import ApiKey
from atg.users.user import User
from tests import handlers

USER = User(id="u1")


async def test_inprocess_invoke():
    target = InProcessTarget(handlers.echo)
    result = await target.invoke("hi", user=USER)
    assert result.ok
    assert result.output == {"echo": "hi"}


async def test_inprocess_invoke_error():
    target = InProcessTarget(handlers.failing)
    result = await target.invoke("hi", user=USER)
    assert not result.ok
    assert "boom" in (result.error or "")


async def test_inprocess_session_collects_turns():
    target = InProcessTarget(handlers.chat)
    session = await target.open_session(user=USER)
    turn = await session.send("hello")
    assert turn.text == "reply-1"
    assert turn.metrics is not None
    assert turn.metrics.latency > 0
    turn2 = await session.send("again")
    assert turn2.text == "reply-3"  # transcript grew: user+assistant+user
    assert len(session.transcript) == 4


async def test_inprocess_streaming_ttft():
    target = InProcessTarget(handlers.streaming_chat)
    session = await target.open_session(user=USER)
    turn = await session.send("go")
    assert turn.text == "hello world"
    assert turn.metrics is not None
    assert turn.metrics.ttft is not None
    assert turn.metrics.ttft < turn.metrics.latency


async def test_http_target(monkeypatch):
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer sk-1"
        body = json.loads(request.content)
        return httpx.Response(200, json={"got": body})

    target = HTTPTarget(url="http://test/api")
    target._clients[USER.id] = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    user = User(id=USER.id, credentials=ApiKey("sk-1"))
    result = await target.invoke({"q": "hi"}, user=user)
    assert result.ok
    assert result.status == 200
    assert result.output == {"got": {"q": "hi"}}
    await target.close()


async def test_http_target_error_status():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="overloaded")

    target = HTTPTarget(url="http://test/api")
    target._clients[USER.id] = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await target.invoke({"q": "hi"}, user=USER)
    assert not result.ok
    assert result.status == 503


def _sse_body() -> bytes:
    chunks = [
        {"choices": [{"delta": {"role": "assistant"}}]},
        {"choices": [{"delta": {"content": "Hel"}}]},
        {"choices": [{"delta": {"content": "lo"}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2,
                                  "total_tokens": 7}},
    ]
    lines = [f"data: {json.dumps(c)}\n\n" for c in chunks]
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


async def test_openai_chat_session_streaming():
    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["stream"] is True
        assert payload["messages"][-1] == {"role": "user", "content": "hi"}
        return httpx.Response(200, content=_sse_body(),
                              headers={"content-type": "text/event-stream"})

    target = OpenAIChatTarget(base_url="http://test/v1", model="test-model")
    target._clients[USER.id] = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    session = await target.open_session(user=USER)
    turn = await session.send("hi")
    assert turn.text == "Hello"
    assert turn.finish_reason == "stop"
    assert turn.usage == {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}
    assert turn.metrics is not None and turn.metrics.ttft is not None
    await target.close()


async def test_openai_chat_invoke_non_streaming():
    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert "stream" not in payload
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "pong"}}]
        })

    target = OpenAIChatTarget(base_url="http://test/v1", model="test-model")
    target._clients[USER.id] = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await target.invoke("ping", user=USER)
    assert result.ok
    assert result.output == "pong"


def test_registry_planned_target_message():
    from atg.config.schema import TargetConfig
    from atg.targets.registry import build_target

    with pytest.raises(NotImplementedError, match="planned"):
        build_target(TargetConfig.model_validate({"type": "openai_responses"}))
