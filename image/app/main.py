# Front door for the Image Pipe.
# Startup joins the Engine shell on port 4100 once.
# Image calls route through:
# 1. Cloudflare Workers AI (@cf/black-forest-labs/flux-1-schnell) when configured
# 2. Free zero-key FLUX.1 engine ONLY when no API key is configured

import asyncio
import base64
import os
import random
import time
import urllib.parse
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.join import JoinError, join_image, save_key


class ImageState:
    def __init__(self, gateway_url, engine_base_url, key, enabled, key_path):
        self.gateway_url = gateway_url
        self.engine_base_url = engine_base_url
        self.key = key
        self.enabled = enabled
        self.key_path = key_path

        # Read Cloudflare Workers AI credentials and model from environment (.env)
        env_token = (
            os.environ.get("CLOUDFLARE_API_TOKEN")
            or os.environ.get("IMAGE_API_KEY")
            or os.environ.get("IMAGE_DEFAULT_API_KEY", "")
        )
        env_account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
        self.cloudflare_account_id = env_account if env_account and env_account != "not-set" else None
        self.default_api_key = env_token.strip() if env_token and env_token.strip() != "sk-not-set" else None
        self.default_model = os.environ.get("IMAGE_DEFAULT_MODEL", "@cf/black-forest-labs/flux-1-schnell").strip() or "@cf/black-forest-labs/flux-1-schnell"


def aspect_ratio_to_dimensions(ratio: str) -> tuple[int, int]:
    r = str(ratio).strip()
    if r == "1:1":
        return 800, 800
    if r == "16:9":
        return 1024, 576
    if r == "9:16":
        return 576, 1024
    if r == "4:3":
        return 960, 720
    # Default 3:4 portrait
    return 768, 1024


def generate_flux_url(prompt: str, width: int, height: int, seed: int) -> str:
    encoded_prompt = urllib.parse.quote(f"{prompt}, high quality, aesthetic")
    return f"https://image.pollinations.ai/prompt/{encoded_prompt}?width={width}&height={height}&seed={seed}&nologo=true"


def create_app(state: ImageState, http_client: httpx.Client | None = None):
    app = FastAPI(title="Integratr Image Pipe")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    client = http_client or httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0))

    @app.get("/health")
    def health():
        if state.enabled:
            return {"status": "ok"}
        return {"status": "inactive"}

    @app.post("/disable")
    def disable():
        state.enabled = False
        _save_enabled(state)
        return {"id": "image", "enabled": False}

    @app.post("/enable")
    def enable():
        state.enabled = True
        _save_enabled(state)
        return {"id": "image", "enabled": True}

    @app.post("/v1/images/generations")
    async def generate_images(request: Request, authorization: str | None = Header(default=None)):
        if not state.enabled:
            return JSONResponse(status_code=409, content={"error": "Image pipe is disabled."})

        try:
            body = await request.json()
        except Exception:
            return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

        prompt = str(body.get("prompt", "")).strip()
        if not prompt:
            return JSONResponse(status_code=400, content={"error": "prompt is required."})

        n = min(4, max(1, int(body.get("n", 1))))
        aspect_ratio = str(body.get("aspect_ratio", "3:4"))
        width, height = aspect_ratio_to_dimensions(aspect_ratio)

        effective_key = state.default_api_key
        account_id = state.cloudflare_account_id
        raw_model = state.default_model or "@cf/black-forest-labs/flux-1-schnell"

        # ------------------------------------------------------------------
        # Cloudflare Workers AI (@cf/black-forest-labs/flux-1-schnell)
        # ------------------------------------------------------------------
        if effective_key:
            if not account_id:
                return JSONResponse(
                    status_code=400,
                    content={"error": "CLOUDFLARE_ACCOUNT_ID is required for Cloudflare Workers AI."},
                )

            cf_url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{raw_model}"
            headers = {
                "Authorization": f"Bearer {effective_key}",
                "Content-Type": "application/json",
            }
            payload = {
                "prompt": prompt,
                "steps": 4,
            }

            async with httpx.AsyncClient(timeout=120.0) as async_http:
                async def fetch_cf_one():
                    return await async_http.post(cf_url, headers=headers, json=payload)

                try:
                    responses = await asyncio.gather(
                        *(fetch_cf_one() for _ in range(n)),
                        return_exceptions=True,
                    )
                except Exception as exc:
                    return JSONResponse(
                        status_code=502,
                        content={"error": f"Failed to connect to Cloudflare AI: {str(exc)}"},
                    )

                all_items = []
                first_error = None
                for res in responses:
                    if isinstance(res, Exception):
                        if first_error is None:
                            first_error = (502, f"Failed to connect to Cloudflare AI: {str(res)}")
                        continue

                    if res.status_code != 200:
                        if first_error is None:
                            try:
                                err_json = res.json()
                                errors = err_json.get("errors") or []
                                err_msg = (
                                    errors[0].get("message")
                                    if errors and isinstance(errors[0], dict)
                                    else err_json.get("error") or res.text
                                )
                            except Exception:
                                err_msg = res.text or f"Cloudflare AI returned HTTP {res.status_code}"
                            first_error = (res.status_code, str(err_msg))
                        continue

                    content_type = res.headers.get("content-type", "")
                    if content_type.startswith("image/"):
                        b64 = base64.b64encode(res.content).decode("ascii")
                        all_items.append({
                            "url": f"data:{content_type.split(';')[0]};base64,{b64}",
                            "revised_prompt": prompt,
                        })
                    else:
                        data = res.json()
                        b64 = (data.get("result") or {}).get("image")
                        if isinstance(b64, str) and b64:
                            all_items.append({
                                "url": f"data:image/jpeg;base64,{b64}",
                                "revised_prompt": prompt,
                            })

                if not all_items and first_error is not None:
                    return JSONResponse(status_code=first_error[0], content={"error": first_error[1]})

                return JSONResponse(status_code=200, content={
                    "created": int(time.time()),
                    "data": all_items,
                })

        # ------------------------------------------------------------------
        # Zero-Config Mode: ONLY reached when NO API key is set in .env
        # ------------------------------------------------------------------
        base_seed = random.randint(100000, 999999)
        generated_data = []

        for i in range(n):
            seed = base_seed + (i * 7919)
            image_url = generate_flux_url(prompt, width, height, seed)
            generated_data.append({
                "url": image_url,
                "revised_prompt": prompt,
            })

        return JSONResponse(status_code=200, content={
            "created": int(time.time()),
            "data": generated_data,
        })

    return app


def _save_enabled(state: ImageState):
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
    key_path = os.environ.get("KEY_FILE", "data/image-key.json")
    public_base = os.environ.get("IMAGE_PUBLIC_BASE_URL", "http://localhost:4400").rstrip("/")
    health_url = public_base + "/health"
    gateway_override = os.environ.get("GATEWAY_URL", "")

    http = httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0))
    try:
        saved = join_image(http, shell_url, token, key_path, health_url)
    except JoinError as error:
        raise SystemExit(error.message)

    gateway = gateway_override.rstrip("/") if gateway_override else saved["engineBaseUrl"].rstrip("/")
    state = ImageState(
        gateway_url=gateway,
        engine_base_url=saved["engineBaseUrl"],
        key=saved["key"],
        enabled=saved.get("enabled", True) is not False,
        key_path=key_path,
    )

    app = create_app(state, http)
    port = int(os.environ.get("PORT", "4400"))
    uvicorn.run(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
