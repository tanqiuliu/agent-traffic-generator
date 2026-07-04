"""A2A (Agent2Agent) protocol target: JSON-RPC ``message/send`` (design §8).

Server-managed session state: the adapter tracks the A2A task id / context id
and resends them each turn, mapping the ``input-required`` task state onto the
normalized AwaitingInput event and terminal states onto TaskTerminal. Streaming
(``message/stream``) is a planned extension; message/send covers request/response
and turn-based conversations.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from atg.errors import TargetError
from atg.targets.base import BaseTarget, InvokeResult, Session
from atg.targets.events import AgentEvent, AwaitingInput, TaskTerminal, TextDelta, TurnCompleted
from atg.users.user import User

_TERMINAL_STATES = {"completed", "failed", "canceled", "rejected"}


def _text_parts(parts: list[dict[str, Any]] | None) -> str:
    return "".join(p.get("text", "") for p in parts or [] if p.get("kind") == "text")


def _extract_text(result: dict[str, Any]) -> str:
    """Pull agent text out of an A2A Message or Task result."""
    if result.get("kind") == "message" or "parts" in result:
        return _text_parts(result.get("parts"))
    pieces = []
    status_message = (result.get("status") or {}).get("message")
    if status_message:
        pieces.append(_text_parts(status_message.get("parts")))
    for artifact in result.get("artifacts") or []:
        pieces.append(_text_parts(artifact.get("parts")))
    return "".join(pieces)


class A2ASession(Session):
    def __init__(self, target: A2ATarget, user: User):
        super().__init__()
        self._target = target
        self._user = user
        self.task_id: str | None = None
        self.context_id: str | None = None

    async def _stream(self, text: str) -> AsyncIterator[AgentEvent]:
        result = await self._target.send_message(
            text, self._user, task_id=self.task_id, context_id=self.context_id
        )
        # Track server-side session identity for the next turn.
        if result.get("kind") == "task" or "status" in result:
            self.task_id = result.get("id", self.task_id)
        self.context_id = result.get("contextId", self.context_id)

        reply = _extract_text(result)
        if reply:
            yield TextDelta(text=reply)
        state = ((result.get("status") or {}).get("state")
                 if "status" in result else "completed")
        if state == "input-required":
            yield AwaitingInput()
        elif state in _TERMINAL_STATES:
            yield TaskTerminal(status=state)
            self.task_id = None  # a terminal task cannot take more messages
        yield TurnCompleted(finish_reason=state)


class A2ATarget(BaseTarget):
    supports_sessions = True

    def __init__(self, **config: Any):
        self._url: str = config["url"]
        self._headers: dict[str, str] = config.get("headers", {})
        self._timeout = float(config.get("request_timeout", 120.0))
        self._clients: dict[str, httpx.AsyncClient] = {}

    def _client(self, user: User) -> httpx.AsyncClient:
        client = self._clients.get(user.id)
        if client is None:
            client = httpx.AsyncClient(timeout=self._timeout)
            self._clients[user.id] = client
        return client

    async def send_message(self, text: str, user: User, *,
                           task_id: str | None = None,
                           context_id: str | None = None) -> dict[str, Any]:
        creds = await user.resolve_credentials()
        message: dict[str, Any] = {
            "role": "user",
            "parts": [{"kind": "text", "text": text}],
            "messageId": uuid.uuid4().hex,
        }
        if task_id:
            message["taskId"] = task_id
        if context_id:
            message["contextId"] = context_id
        response = await self._client(user).post(
            self._url,
            json={"jsonrpc": "2.0", "id": uuid.uuid4().hex,
                  "method": "message/send", "params": {"message": message}},
            headers={**self._headers, **creds.headers},
        )
        response.raise_for_status()
        body = response.json()
        if "error" in body:
            raise TargetError(f"A2A error {body['error'].get('code')}: "
                              f"{body['error'].get('message')}")
        return body["result"]

    async def invoke(self, input: Any, *, user: User) -> InvokeResult:
        start = time.perf_counter()
        try:
            result = await self.send_message(str(input), user)
            latency = time.perf_counter() - start
            state = ((result.get("status") or {}).get("state")
                     if "status" in result else "completed")
            ok = state not in {"failed", "canceled", "rejected"}
            return InvokeResult(ok=ok, output=_extract_text(result), latency=latency,
                                error=None if ok else f"task state: {state}")
        except (httpx.HTTPError, TargetError) as e:
            return InvokeResult(ok=False, error=f"{type(e).__name__}: {e}",
                                latency=time.perf_counter() - start)

    async def open_session(self, *, user: User) -> Session:
        return A2ASession(self, user)

    async def close(self) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()
