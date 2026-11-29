# Front door for the Chat pipe.
#
# Startup joins the Engine shell on port 4100 once.
# Chat calls go only to the gateway on port 4000.
#
# Routes:
#   GET  /health
#   POST /disable
#   POST /enable
#   POST /v1/chat/completions

import json
import os
import uuid

import httpx
import uvicorn
from fastapi import FastAPI, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from app.chat import check_messages, forward_chat, gateway_url, open_chat_stream, public_error
from app.join import JoinError, join_chat, save_key


class ChatState:
    def __init__(self, gateway_url, engine_base_url, key, enabled, key_path):
        self.gateway_url = gateway_url
        self.engine_base_url = engine_base_url
        self.key = key
        self.enabled = enabled
        self.key_path = key_path


def create_app(state, http):
    app = FastAPI(title="Integratr Chat Pipe")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def http_health():
        if state.enabled:
            return {"status": "ok"}
        return {"status": "inactive"}

    @app.post("/disable")
    def http_disable():
        state.enabled = False
        _save_enabled(state)
        return {"id": "chat", "enabled": False}

    @app.post("/enable")
    def http_enable():
        state.enabled = True
        _save_enabled(state)
        return {"id": "chat", "enabled": True}

    @app.post("/v1/chat/completions")
    async def http_chat(
        request: Request,
        x_request_id: str | None = Header(default=None),
    ):
        if state.enabled is False:
            return JSONResponse(status_code=409, content={"error": "Chat is disabled."})

        try:
            body = await request.json()
        except Exception:
            return JSONResponse(status_code=400, content={"error": "Request body must be JSON."})

        problem = check_messages(body)
        if problem is not None:
            return JSONResponse(status_code=400, content={"error": problem})

        request_id = x_request_id if isinstance(x_request_id, str) and x_request_id != "" else str(uuid.uuid4())
        messages = list(body["messages"])
        thought_steps = []

        stream = body.get("stream") is True
        if stream:
            return _stream_chat(http, state, messages, thought_steps, request_id)

        try:
            response = forward_chat(http, state.gateway_url, state.key, messages, False, request_id)
        except httpx.HTTPError:
            return JSONResponse(status_code=502, content={"error": "The model is not answering. Try again."})

        try:
            payload = response.json()
        except ValueError:
            payload = None

        if response.status_code != 200:
            status_code, message = public_error(response.status_code, payload)
            return JSONResponse(status_code=status_code, content={"error": message})

        return JSONResponse(status_code=200, content=payload)

    return app


def _save_enabled(state):
    save_key(
        state.key_path,
        {
            "key": state.key,
            "engineBaseUrl": state.engine_base_url,
            "enabled": state.enabled,
        },
    )


def _stream_chat(http, state, messages, thought_steps, request_id):
    try:
        opened = open_chat_stream(http, state.gateway_url, state.key, messages, request_id)
        response = opened.__enter__()
    except httpx.HTTPError:
        return JSONResponse(status_code=502, content={"error": "The model is not answering. Try again."})

    if response.status_code != 200:
        try:
            payload = response.json()
        except Exception:
            payload = None
        opened.__exit__(None, None, None)
        status_code, message = public_error(response.status_code, payload)
        return JSONResponse(status_code=status_code, content={"error": message})

    def chunks():
        line = json.dumps({"object": "integratr.thought", "steps": thought_steps})
        yield ("data: " + line + "\n\n").encode("utf-8")
        try:
            for chunk in response.iter_bytes():
                yield chunk
        finally:
            opened.__exit__(None, None, None)

    return StreamingResponse(chunks(), status_code=200, media_type="text/event-stream")


def main():
    shell_url = os.environ.get("ENGINE_SHELL_URL", "http://localhost:4100")
    token = os.environ.get("INSTALL_TOKEN", "")
    key_path = os.environ.get("KEY_FILE", "data/chat-key.json")
    public_base = os.environ.get("CHAT_PUBLIC_BASE_URL", "http://localhost:4200").rstrip("/")
    health_url = public_base + "/health"
    gateway_override = os.environ.get("GATEWAY_URL", "")

    http = httpx.Client(timeout=httpx.Timeout(180.0, connect=10.0))
    try:
        saved = join_chat(http, shell_url, token, key_path, health_url)
    except JoinError as error:
        raise SystemExit(error.message)

    gateway = gateway_url(saved["engineBaseUrl"], gateway_override)
    state = ChatState(
        gateway_url=gateway,
        engine_base_url=saved["engineBaseUrl"],
        key=saved["key"],
        enabled=saved.get("enabled", True) is not False,
        key_path=key_path,
    )

    app = create_app(state, http)
    port = int(os.environ.get("PORT", "4200"))
    uvicorn.run(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
