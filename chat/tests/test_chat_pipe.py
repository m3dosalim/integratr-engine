# The Chat pipe joins the shell, then forwards chat to the gateway.

import json

from fastapi.testclient import TestClient

from app.chat import build_gateway_body
from app.join import join_chat
from app.main import ChatState, create_app


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeStream:
    def __init__(self, status_code, chunks, payload=None):
        self.status_code = status_code
        self._chunks = chunks
        self._payload = payload
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.closed = True
        return False

    def iter_bytes(self):
        for chunk in self._chunks:
            yield chunk

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        return self.responses.pop(0)

    def stream(self, method, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers, "stream": True})
        return self.responses.pop(0)


def test_join_registers_once_then_marks_ready(tmp_path):
    key_path = tmp_path / "chat-key.json"
    http = FakeHttp(
        [
            FakeResponse(200, {"id": "chat", "engineBaseUrl": "http://localhost:4000", "key": "sk-chat"}),
            FakeResponse(200, {"id": "chat", "desiredState": "active", "healthUrl": "http://chat:4200/health"}),
        ]
    )

    # Step 1. The first start registers with the shell and marks ready.
    saved = join_chat(http, "http://localhost:4100", "install-once", key_path, "http://chat:4200/health")
    assert saved["key"] == "sk-chat"
    assert saved["engineBaseUrl"] == "http://localhost:4000"
    assert http.calls[0]["url"] == "http://localhost:4100/pipes/register"
    assert http.calls[0]["json"]["models"] == ["chat-default"]
    assert http.calls[0]["json"]["engineApi"] == "1"
    assert http.calls[1]["url"] == "http://localhost:4100/pipes/ready"
    assert http.calls[1]["json"]["healthUrl"] == "http://chat:4200/health"
    assert http.calls[1]["headers"]["Authorization"] == "Bearer sk-chat"

    # Step 2. A restart reads the saved key and does not register again.
    again = join_chat(FakeHttp([]), "http://localhost:4100", "", key_path, "http://chat:4200/health")
    assert again["key"] == "sk-chat"
    assert len(http.calls) == 2


def test_chat_forward_names_the_alias_and_the_spend_ids():
    body = build_gateway_body([{"role": "user", "content": "Hello"}], False, "req-1")
    assert body["model"] == "chat-default"
    assert body["metadata"]["pipeId"] == "chat"
    assert body["metadata"]["requestId"] == "req-1"
    assert body["metadata"]["spend_logs_metadata"]["requestId"] == "req-1"
    streamed = build_gateway_body([{"role": "user", "content": "Hello"}], True, "req-2")
    assert streamed["stream"] is True


def test_disable_refuses_the_next_chat_call(tmp_path):
    key_path = tmp_path / "chat-key.json"
    state = ChatState(
        gateway_url="http://localhost:4000",
        engine_base_url="http://localhost:4000",
        key="sk-chat",
        enabled=True,
        key_path=key_path,
    )
    http = FakeHttp([FakeResponse(200, {"choices": [{"message": {"content": "Hi"}}]})])
    client = TestClient(create_app(state, http))

    # Step 1. An enabled pipe forwards the messages to the gateway.
    sent = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "Hello"}]})
    assert sent.status_code == 200
    assert http.calls[0]["url"] == "http://localhost:4000/v1/chat/completions"
    assert http.calls[0]["json"]["model"] == "chat-default"
    assert http.calls[0]["headers"]["Authorization"] == "Bearer sk-chat"

    # Step 2. Disable stops the next call before it can reach the gateway.
    stopped = client.post("/disable")
    assert stopped.status_code == 200
    assert client.get("/health").json()["status"] == "inactive"
    refused = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "Again"}]})
    assert refused.status_code == 409
    assert len(http.calls) == 1

    # Step 3. The saved flag stays disabled, and enable turns chat back on.
    saved = json.loads(key_path.read_text(encoding="utf-8"))
    assert saved["enabled"] is False
    client.post("/enable")
    assert client.get("/health").json()["status"] == "ok"


def _client(tmp_path, http):
    state = ChatState(
        gateway_url="http://localhost:4000",
        engine_base_url="http://localhost:4000",
        key="sk-chat",
        enabled=True,
        key_path=tmp_path / "chat-key.json",
    )
    return TestClient(create_app(state, http))


def test_a_caller_receives_the_live_stream(tmp_path):
    chunks = [
        b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n',
        b"data: [DONE]\n\n",
    ]
    http = FakeHttp([FakeStream(200, chunks)])
    client = _client(tmp_path, http)

    # Step 1. Read the body the way a browser reads a stream, chunk by chunk.
    with client.stream(
        "POST",
        "/v1/chat/completions",
        json={"stream": True, "messages": [{"role": "user", "content": "Hello"}]},
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        received = b"".join(response.iter_bytes())

    assert b"integratr.thought" in received
    assert b"Hi" in received
    assert http.calls[0]["stream"] is True
    assert http.calls[0]["json"]["stream"] is True


def test_gateway_failures_become_sentences(tmp_path):
    http = FakeHttp(
        [
            FakeResponse(429, {"error": {"message": "Rate limit reached"}}),
            FakeResponse(400, {"error": {"message": "Budget exceeded for key"}}),
            FakeResponse(503, {"error": "upstream down"}),
        ]
    )
    client = _client(tmp_path, http)
    message = {"messages": [{"role": "user", "content": "Hello"}]}

    limited = client.post("/v1/chat/completions", json=message)
    assert limited.status_code == 429
    assert limited.json()["error"] == "Rate limited, try again."

    budget = client.post("/v1/chat/completions", json=message)
    assert budget.status_code == 402
    assert budget.json()["error"] == "Budget is used up."

    down = client.post("/v1/chat/completions", json=message)
    assert down.status_code == 502
    assert down.json()["error"] == "The model is not answering. Try again."


def test_a_browser_on_another_port_is_allowed(tmp_path):
    client = _client(tmp_path, FakeHttp([]))
    response = client.get("/health", headers={"Origin": "http://localhost:3000"})
    assert response.headers["access-control-allow-origin"] == "*"


def test_bad_requests_are_rejected(tmp_path):
    client = _client(tmp_path, FakeHttp([]))

    empty = client.post("/v1/chat/completions", json={"messages": []})
    assert empty.status_code == 400

    blank = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "  "}]})
    assert blank.status_code == 400

    broken = client.post(
        "/v1/chat/completions",
        content=b"not-json",
        headers={"content-type": "application/json"},
    )
    assert broken.status_code == 400
    assert broken.json()["error"] == "Request body must be JSON."
