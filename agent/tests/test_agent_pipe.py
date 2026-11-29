from fastapi.testclient import TestClient

from app.image_tool import make_generate_image
from app.join import join_agent
from app.main import AgentState, create_app


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeHttp:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        return self.responses.pop(0)


def test_join_registers_agent_once(tmp_path):
    key_path = tmp_path / "agent-key.json"
    http = FakeHttp(
        [
            FakeResponse(200, {"id": "agent", "engineBaseUrl": "http://localhost:4000", "key": "sk-agent"}),
            FakeResponse(200, {"id": "agent", "desiredState": "active", "healthUrl": "http://agent:4500/health"}),
        ]
    )

    # Step 1. The first start registers with chat-default only.
    saved = join_agent(http, "http://localhost:4100", "install-once", key_path, "http://agent:4500/health")
    assert saved["key"] == "sk-agent"
    assert http.calls[0]["json"]["id"] == "agent"
    assert http.calls[0]["json"]["models"] == ["chat-default"]
    assert http.calls[1]["json"]["healthUrl"] == "http://agent:4500/health"

    # Step 2. A restart reads the saved key and does not register again.
    again = join_agent(FakeHttp([]), "http://localhost:4100", "", key_path, "http://agent:4500/health")
    assert again["key"] == "sk-agent"


def test_health_and_disable(tmp_path):
    state = AgentState(
        gateway_url="http://localhost:4000",
        engine_base_url="http://localhost:4000",
        key="sk-agent",
        enabled=True,
        key_path=str(tmp_path / "agent-key.json"),
        image_pipe_url="http://localhost:4400",
    )
    client = TestClient(create_app(state))
    assert client.get("/health").json() == {"status": "ok"}
    assert client.post("/disable").json() == {"id": "agent", "enabled": False}
    assert client.get("/health").json() == {"status": "inactive"}
    refused = client.post("/v1/agent/run", json={"prompt": "Draw a bottle"})
    assert refused.status_code == 409
    assert client.post("/enable").json() == {"id": "agent", "enabled": True}


def test_image_tool_posts_to_the_image_pipe():
    http = FakeHttp([FakeResponse(200, {"data": [{"url": "https://example.com/pic.png"}]})])
    generate_image = make_generate_image("http://image:4400", http=http)
    result = generate_image("a matte bottle", "3:4")
    assert "1 image" in result
    assert http.calls[0]["url"] == "http://image:4400/v1/images/generations"
    assert http.calls[0]["json"]["prompt"] == "a matte bottle"
    assert http.calls[0]["json"]["aspect_ratio"] == "3:4"
