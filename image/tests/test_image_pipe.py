from fastapi.testclient import TestClient
from app.main import create_app, ImageState, aspect_ratio_to_dimensions


def test_aspect_ratio_to_dimensions():
    assert aspect_ratio_to_dimensions("1:1") == (800, 800)
    assert aspect_ratio_to_dimensions("16:9") == (1024, 576)
    assert aspect_ratio_to_dimensions("9:16") == (576, 1024)
    assert aspect_ratio_to_dimensions("4:3") == (960, 720)
    assert aspect_ratio_to_dimensions("3:4") == (768, 1024)


def test_image_pipe_health():
    state = ImageState(
        gateway_url="http://mock-gateway",
        engine_base_url="http://mock-engine",
        key="mock-key",
        enabled=True,
        key_path="mock-key.json",
    )
    app = create_app(state)
    client = TestClient(app)

    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def test_image_generation_zero_key_fallback():
    state = ImageState(
        gateway_url="http://mock-gateway",
        engine_base_url="http://mock-engine",
        key="mock-key",
        enabled=True,
        key_path="mock-key.json",
    )
    app = create_app(state)
    client = TestClient(app)

    res = client.post("/v1/images/generations", json={
        "prompt": "sunset over Tokyo skyline",
        "n": 2,
        "aspect_ratio": "16:9",
    })
    assert res.status_code == 200
    data = res.json()
    assert "data" in data
    assert len(data["data"]) == 2
    assert "pollinations.ai" in data["data"][0]["url"]
    assert "width=1024&height=576" in data["data"][0]["url"]
