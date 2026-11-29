# Front door for the Voice pipe.
#
# Startup joins the Engine shell on port 4100.
# Hear, chat, and speak go only to the gateway on port 4000.
# This pipe does not load a voice library. It only asks for Engine aliases.
#
# Routes:
#   GET  /health
#   POST /disable
#   POST /enable
#   POST /v1/audio/transcriptions
#   POST /v1/chat/completions
#   POST /v1/audio/speech

import os

import httpx
import uvicorn
from fastapi import FastAPI, File, Header, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.gateway import gateway_url
from app.join import JoinError, join_voice, save_key

VOICE_INSTRUCTION = (
    "You are a spoken assistant. Keep answers to one or two short sentences. "
    "Do not use lists, markdown, or emojis."
)


class VoiceState:
    def __init__(self, gateway_url, engine_base_url, key, enabled, key_path):
        self.gateway_url = gateway_url
        self.engine_base_url = engine_base_url
        self.key = key
        self.enabled = enabled
        self.key_path = key_path


def create_app(state, http=None):
    app = FastAPI()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    client = http or httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0))

    @app.get("/health")
    def http_health():
        if state.enabled:
            return {"status": "ok"}
        return {"status": "inactive"}

    @app.post("/disable")
    def http_disable():
        state.enabled = False
        _save_enabled(state)
        return {"id": "voice", "enabled": False}

    @app.post("/enable")
    def http_enable():
        state.enabled = True
        _save_enabled(state)
        return {"id": "voice", "enabled": True}

    @app.post("/v1/audio/transcriptions")
    async def http_transcribe(file: UploadFile = File(...)):
        # Step 1. A disabled pipe does not spend.
        if state.enabled is False:
            return JSONResponse(status_code=409, content={"error": "Voice is disabled."})

        # Step 2. Ask the Engine for transcribe-default. The provider stays in LiteLLM.
        data = await file.read()
        url = state.gateway_url.rstrip("/") + "/v1/audio/transcriptions"
        headers = {"Authorization": "Bearer " + state.key}
        files = {"file": (file.filename or "audio.webm", data, file.content_type or "audio/webm")}
        try:
            res = client.post(url, headers=headers, files=files, data={"model": "transcribe-default"})
        except httpx.HTTPError:
            return JSONResponse(status_code=502, content={"error": "Transcription did not answer."})
        try:
            body = res.json()
        except ValueError:
            return JSONResponse(status_code=502, content={"error": "Transcription body was not JSON."})
        return JSONResponse(status_code=res.status_code, content=body)

    @app.post("/v1/chat/completions")
    async def http_chat(request: Request, x_request_id: str | None = Header(default=None)):
        # Step 1. A disabled pipe does not spend.
        if state.enabled is False:
            return JSONResponse(status_code=409, content={"error": "Voice is disabled."})

        payload = await request.json()
        messages = payload.get("messages")
        if not isinstance(messages, list) or len(messages) == 0:
            return JSONResponse(status_code=400, content={"error": "messages must be a non-empty list."})

        # Step 2. Keep a spoken system line if the caller did not send one.
        has_system = False
        for item in messages:
            if isinstance(item, dict) and item.get("role") == "system":
                has_system = True
        if has_system is False:
            messages = [{"role": "system", "content": VOICE_INSTRUCTION}] + messages

        request_id = x_request_id or "voice"
        body = {
            "model": "chat-default",
            "messages": messages,
            "stream": bool(payload.get("stream", True)),
            "max_tokens": 120,
            "metadata": {"pipeId": "voice", "requestId": request_id},
        }
        url = state.gateway_url.rstrip("/") + "/v1/chat/completions"
        headers = {
            "Authorization": "Bearer " + state.key,
            "Content-Type": "application/json",
        }

        if body["stream"] is False:
            try:
                res = client.post(url, headers=headers, json=body)
            except httpx.HTTPError:
                return JSONResponse(status_code=502, content={"error": "Chat did not answer."})
            try:
                return JSONResponse(status_code=res.status_code, content=res.json())
            except ValueError:
                return JSONResponse(status_code=502, content={"error": "Chat body was not JSON."})

        try:
            opened = client.stream("POST", url, headers=headers, json=body)
            response = opened.__enter__()
        except httpx.HTTPError:
            return JSONResponse(status_code=502, content={"error": "Chat did not answer."})

        if response.status_code != 200:
            try:
                failed = response.json()
            except ValueError:
                failed = None
            opened.__exit__(None, None, None)
            return JSONResponse(status_code=response.status_code, content=failed or {"error": "Chat did not answer."})

        def chunks():
            try:
                for chunk in response.iter_bytes():
                    yield chunk
            finally:
                opened.__exit__(None, None, None)

        return StreamingResponse(chunks(), status_code=200, media_type="text/event-stream")

    @app.post("/v1/audio/speech")
    async def http_speech(request: Request):
        # Step 1. A disabled pipe does not spend.
        if state.enabled is False:
            return JSONResponse(status_code=409, content={"error": "Voice is disabled."})

        payload = await request.json()
        text = payload.get("input") or payload.get("text")
        if not isinstance(text, str) or text.strip() == "":
            return JSONResponse(status_code=400, content={"error": "text is required."})

        # Step 2. Ask the Engine for speech-default. The speaker stays in LiteLLM.
        url = state.gateway_url.rstrip("/") + "/v1/audio/speech"
        headers = {"Authorization": "Bearer " + state.key, "Content-Type": "application/json"}
        body = {
            "model": "speech-default",
            "input": text.strip(),
            "voice": payload.get("voice", "alloy"),
            "response_format": payload.get("response_format", "mp3"),
        }
        try:
            res = client.post(url, headers=headers, json=body)
        except httpx.HTTPError:
            return JSONResponse(status_code=502, content={"error": "Speech did not answer."})
        media = res.headers.get("content-type", "audio/mpeg")
        return Response(content=res.content, media_type=media, status_code=res.status_code)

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


def main():
    shell_url = os.environ.get("ENGINE_SHELL_URL", "http://localhost:4100")
    token = os.environ.get("INSTALL_TOKEN", "")
    key_path = os.environ.get("KEY_FILE", "data/voice-key.json")
    public_base = os.environ.get("VOICE_PUBLIC_BASE_URL", "http://localhost:4300").rstrip("/")
    health_url = public_base + "/health"
    gateway_override = os.environ.get("GATEWAY_URL", "")

    http = httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0))
    try:
        saved = join_voice(http, shell_url, token, key_path, health_url)
    except JoinError as error:
        raise SystemExit(error.message)

    state = VoiceState(
        gateway_url=gateway_url(saved["engineBaseUrl"], gateway_override),
        engine_base_url=saved["engineBaseUrl"],
        key=saved["key"],
        enabled=saved.get("enabled", True) is not False,
        key_path=key_path,
    )
    app = create_app(state, http)
    port = int(os.environ.get("PORT", "4300"))
    uvicorn.run(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
