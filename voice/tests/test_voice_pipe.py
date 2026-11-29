from fastapi.testclient import TestClient

from app.join import join_voice
from app.main import VoiceState, create_app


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


def test_join_registers_voice_once(tmp_path):
    key_path = tmp_path / "voice-key.json"
    http = FakeHttp(
        [
            FakeResponse(200, {"id": "voice", "engineBaseUrl": "http://localhost:4000", "key": "sk-voice"}),
            FakeResponse(200, {"id": "voice", "desiredState": "active", "healthUrl": "http://voice:4300/health"}),
        ]
    )

    saved = join_voice(http, "http://localhost:4100", "install-once", key_path, "http://voice:4300/health")
    assert saved["key"] == "sk-voice"
    assert http.calls[0]["json"]["id"] == "voice"
    assert http.calls[0]["json"]["models"] == ["transcribe-default", "chat-default", "speech-default"]
    assert http.calls[1]["json"]["healthUrl"] == "http://voice:4300/health"

    again = join_voice(FakeHttp([]), "http://localhost:4100", "", key_path, "http://voice:4300/health")
    assert again["key"] == "sk-voice"


def test_health_and_disable(tmp_path):
    state = VoiceState(
        gateway_url="http://localhost:4000",
        engine_base_url="http://localhost:4000",
        key="sk-voice",
        enabled=True,
        key_path=str(tmp_path / "voice-key.json"),
    )
    client = TestClient(create_app(state))
    assert client.get("/health").json() == {"status": "ok"}
    assert client.post("/disable").json() == {"id": "voice", "enabled": False}
    assert client.get("/health").json() == {"status": "inactive"}
    assert client.post("/enable").json() == {"id": "voice", "enabled": True}
