"""The spy: a real HTTP/SSE mock agent server for black-box functional tests.

Runs a ThreadingHTTPServer on a real socket and records everything it observes
(arrival time, auth headers, body, concurrent in-flight high-water mark), so tests
assert against server-side ground truth rather than ATG's own bookkeeping.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def _chat_body(text: str, total_tokens: int = 10) -> dict:
    return {
        "id": "chatcmpl-mock",
        "object": "chat.completion",
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": text},
            "finish_reason": "stop",
        }],
        "usage": {
            "prompt_tokens": total_tokens // 2,
            "completion_tokens": total_tokens - total_tokens // 2,
            "total_tokens": total_tokens,
        },
    }


class _Handler(BaseHTTPRequestHandler):
    server: Any  # ThreadingHTTPServer with .agent back-reference

    def log_message(self, *args: Any) -> None:  # silence request logging
        pass

    def do_POST(self) -> None:
        spy: MockAgentServer = self.server.agent
        arrival = time.monotonic()
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        spy._enter()
        try:
            spy._record({
                "path": self.path,
                "t": arrival,
                "auth": self.headers.get("Authorization"),
                "x_user": self.headers.get("x-user"),
                "body": body,
            })
            self._route(spy, body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # client cancelled mid-response (timeout tests)
        finally:
            spy._leave()

    def _route(self, spy: MockAgentServer, body: dict) -> None:
        if self.path == "/api/answer":
            if spy.latency:
                time.sleep(spy.latency)
            self._send_json(200, {"ok": True, "echo": body})
        elif self.path == "/api/error":
            self._send_json(500, {"error": "injected failure"})
        elif self.path == "/api/hang":
            time.sleep(spy.hang_seconds)
            self._send_json(200, {"ok": True})
        elif self.path == "/v1/chat/completions":
            messages = body.get("messages", [])
            reply = f"reply-{len(messages)}"
            if body.get("stream"):
                self._send_sse(spy, reply)
            else:
                self._send_json(200, _chat_body(reply))
        elif self.path == "/otlp/v1/metrics":
            self._send_json(200, {"partialSuccess": {}})  # OTLP collector stub
        elif self.path == "/anthropic/v1/messages":
            self._route_anthropic(spy, body)
        elif self.path == "/a2a":
            self._route_a2a(spy, body)
        elif self.path == "/sim/v1/chat/completions":
            # Stateless mock LLM for the user simulator: the payload's role-flipped
            # transcript tells us how many turns the simulator has already sent.
            messages = body.get("messages", [])
            prior_turns = sum(1 for m in messages if m.get("role") == "assistant")
            if prior_turns >= spy.sim_stop_after:
                text = "###STOP###"
            else:
                text = f"simulated user turn {prior_turns + 1}"
            self._send_json(200, _chat_body(text, total_tokens=spy.sim_tokens_per_turn))
        else:
            self._send_json(404, {"error": f"no route {self.path}"})

    def _route_anthropic(self, spy: MockAgentServer, body: dict) -> None:
        """Anthropic Messages API: SSE event stream or non-streaming JSON."""
        messages = body.get("messages", [])
        reply = f"reply-{len(messages)}"
        if not body.get("stream"):
            self._send_json(200, {
                "id": "msg_mock", "type": "message", "role": "assistant",
                "content": [{"type": "text", "text": reply}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 5, "output_tokens": 3},
            })
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(payload: dict) -> None:
            self.wfile.write(
                f"event: {payload['type']}\ndata: {json.dumps(payload)}\n\n".encode()
            )
            self.wfile.flush()

        emit({"type": "message_start", "message": {"id": "msg_mock", "role": "assistant"}})
        emit({"type": "content_block_start", "index": 0,
              "content_block": {"type": "text", "text": ""}})
        if spy.ttft_delay:
            time.sleep(spy.ttft_delay)
        for i in range(0, len(reply), 4):
            if i and spy.chunk_delay:
                time.sleep(spy.chunk_delay)
            emit({"type": "content_block_delta", "index": 0,
                  "delta": {"type": "text_delta", "text": reply[i:i + 4]}})
        emit({"type": "content_block_stop", "index": 0})
        emit({"type": "message_delta", "delta": {"stop_reason": "end_turn"},
              "usage": {"output_tokens": 3}})
        emit({"type": "message_stop"})

    def _route_a2a(self, spy: MockAgentServer, body: dict) -> None:
        """A2A JSON-RPC agent that needs one clarification: the first message of a
        task returns input-required; the follow-up completes the task."""
        rpc_id = body.get("id")
        if body.get("method") != "message/send":
            self._send_json(200, {"jsonrpc": "2.0", "id": rpc_id,
                                  "error": {"code": -32601, "message": "method not found"}})
            return
        message = body["params"]["message"]
        text = "".join(p.get("text", "") for p in message.get("parts", []))
        task_id = message.get("taskId")
        with spy._lock:
            if task_id and task_id in spy.a2a_tasks:
                spy.a2a_tasks[task_id].append(text)
                result = {
                    "kind": "task", "id": task_id, "contextId": f"ctx-{task_id}",
                    "status": {"state": "completed"},
                    "artifacts": [{"artifactId": "a1", "parts": [
                        {"kind": "text",
                         "text": f"done: {' + '.join(spy.a2a_tasks[task_id])}"}]}],
                }
            else:
                task_id = f"task-{len(spy.a2a_tasks) + 1}"
                spy.a2a_tasks[task_id] = [text]
                result = {
                    "kind": "task", "id": task_id, "contextId": f"ctx-{task_id}",
                    "status": {"state": "input-required",
                               "message": {"role": "agent", "parts": [
                                   {"kind": "text", "text": f"clarify: {text}?"}]}},
                }
        self._send_json(200, {"jsonrpc": "2.0", "id": rpc_id, "result": result})

    def _send_json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_sse(self, spy: MockAgentServer, reply: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(payload: Any) -> None:
            self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
            self.wfile.flush()

        if spy.ttft_delay:
            time.sleep(spy.ttft_delay)
        pieces = [reply[i:i + 4] for i in range(0, len(reply), 4)] or [""]
        for i, piece in enumerate(pieces):
            if i and spy.chunk_delay:
                time.sleep(spy.chunk_delay)
            emit({"choices": [{"index": 0, "delta": {"content": piece}}]})
        emit({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        emit({"choices": [], "usage": {"prompt_tokens": 5,
                                       "completion_tokens": len(pieces),
                                       "total_tokens": 5 + len(pieces)}})
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


class MockAgentServer:
    def __init__(self) -> None:
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.agent = self  # type: ignore[attr-defined]
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        # Spy state.
        self.requests: list[dict] = []
        self._inflight = 0
        self.max_inflight = 0
        # Behavior knobs (set per test).
        self.latency = 0.0
        self.hang_seconds = 5.0
        self.ttft_delay = 0.0
        self.chunk_delay = 0.0
        self.sim_stop_after = 2
        self.sim_tokens_per_turn = 10
        self.a2a_tasks: dict[str, list[str]] = {}

    def start(self) -> MockAgentServer:
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def _record(self, entry: dict) -> None:
        with self._lock:
            self.requests.append(entry)

    def _enter(self) -> None:
        with self._lock:
            self._inflight += 1
            self.max_inflight = max(self.max_inflight, self._inflight)

    def _leave(self) -> None:
        with self._lock:
            self._inflight -= 1

    # -- query helpers ---------------------------------------------------------

    def observed(self, path: str) -> list[dict]:
        with self._lock:
            return [r for r in self.requests if r["path"] == path]

    def arrival_times(self, path: str) -> list[float]:
        return sorted(r["t"] for r in self.observed(path))
