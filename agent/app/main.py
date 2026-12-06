# Front door for the Agent pipe.
#
# Startup joins the Engine shell on port 4100 once.
# Thinking goes to chat-default on the gateway.
# Pictures go only to the Image pipe.
#
# Routes:
#   GET  /health
#   POST /disable
#   POST /enable
#   POST /v1/agent/run

import os

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from app.file_tools import read_file
from app.gateway import gateway_url
from app.join import JoinError, join_agent, save_key
from app.knowledge_tools import extract_document_text
from app.mcp_client import test_mcp_server
from app.run import stream_job


class AgentState:
    def __init__(self, gateway_url, engine_base_url, key, enabled, key_path, image_pipe_url):
        self.gateway_url = gateway_url
        self.engine_base_url = engine_base_url
        self.key = key
        self.enabled = enabled
        self.key_path = key_path
        self.image_pipe_url = image_pipe_url


def create_app(state):
    app = FastAPI(title="Integratr Agent Pipe")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/")
    def http_root():
        return {
            "service": "Integratr Agent Pipe",
            "status": "ok",
            "ui": "http://localhost:3000",
            "endpoints": ["/health", "/v1/agent/run"],
        }

    @app.get("/health")
    def http_health():
        if state.enabled:
            return {"status": "ok"}
        return {"status": "inactive"}

    @app.post("/disable")
    def http_disable():
        state.enabled = False
        _save_enabled(state)
        return {"id": "agent", "enabled": False}

    @app.post("/enable")
    def http_enable():
        state.enabled = True
        _save_enabled(state)
        return {"id": "agent", "enabled": True}

    @app.post("/v1/agent/run")
    async def http_run(request: Request):
        if state.enabled is False:
            return JSONResponse(status_code=409, content={"error": "Agent is disabled."})

        try:
            body = await request.json()
        except Exception:
            return JSONResponse(status_code=400, content={"error": "Request body must be JSON."})

        prompt = str(body.get("prompt", "")).strip()
        if prompt == "":
            return JSONResponse(status_code=400, content={"error": "prompt is required."})

        pipe_id = str(body.get("pipe_id") or "agent").strip() or "agent"
        raw_api_ids = body.get("api_ids")
        api_ids = [str(x) for x in raw_api_ids] if isinstance(raw_api_ids, list) else None
        raw_images = body.get("images")
        images = [str(x) for x in raw_images if isinstance(x, str)] if isinstance(raw_images, list) else None

        return StreamingResponse(
            stream_job(state, prompt, pipe_id=pipe_id, api_ids=api_ids, images=images),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/v1/agent/mcp/test")
    async def http_mcp_test(request: Request):
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(status_code=400, content={"ok": False, "error": "Request body must be JSON."})
        server = body.get("server") if isinstance(body, dict) and isinstance(body.get("server"), dict) else body
        if not isinstance(server, dict):
            return JSONResponse(status_code=400, content={"ok": False, "error": "server object is required."})
        return test_mcp_server(server)

    @app.post("/v1/knowledge/extract")
    async def http_knowledge_extract(request: Request):
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(status_code=400, content={"ok": False, "error": "Request body must be JSON."})
        raw_rel = str(body.get("raw_rel_path", "")).strip()
        text_rel = str(body.get("text_rel_path", "")).strip()
        ok, message = extract_document_text(raw_rel, text_rel)
        if not ok:
            return JSONResponse(status_code=400, content={"ok": False, "error": message})
        return {"ok": True, "message": message}

    @app.get("/v1/workspace/extract")
    async def http_workspace_extract(path: str = ""):
        rel = str(path or "").strip().lstrip("/\\")
        if not rel:
            return JSONResponse(status_code=400, content={"error": "path is required."})
        content = read_file(rel)
        if isinstance(content, str) and content.startswith("Error"):
            return JSONResponse(status_code=400, content={"error": content})
        return {"content": content}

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
    key_path = os.environ.get("KEY_FILE", "data/agent-key.json")
    public_base = os.environ.get("AGENT_PUBLIC_BASE_URL", "http://localhost:4500").rstrip("/")
    health_url = public_base + "/health"
    gateway_override = os.environ.get("GATEWAY_URL", "")
    image_pipe_url = os.environ.get("IMAGE_PIPE_URL", "http://localhost:4400")

    http = httpx.Client(timeout=httpx.Timeout(180.0, connect=10.0))
    try:
        saved = join_agent(http, shell_url, token, key_path, health_url)
    except JoinError as error:
        print(f"Engine shell not available ({error.message}). Running agent in direct mode.")
        saved = {
            "key": "direct-openrouter",
            "engineBaseUrl": "https://openrouter.ai",
            "enabled": True,
        }

    gateway = gateway_url(saved["engineBaseUrl"], gateway_override)
    state = AgentState(
        gateway_url=gateway,
        engine_base_url=saved["engineBaseUrl"],
        key=saved["key"],
        enabled=saved.get("enabled", True) is not False,
        key_path=key_path,
        image_pipe_url=image_pipe_url,
    )

    app = create_app(state)
    port = int(os.environ.get("PORT", "4500"))
    uvicorn.run(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
