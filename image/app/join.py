# Join the Engine shell once for the Image pipe.
# Port 4100 is only for register and ready.

import json
import time
from pathlib import Path

import httpx


class JoinError(Exception):
    def __init__(self, message):
        self.message = message


def load_saved_key(path):
    key_path = Path(path)
    if not key_path.exists():
        return None

    try:
        saved = json.loads(key_path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            return None
        if not saved.get("key") or not saved.get("engineBaseUrl"):
            return None
        if "enabled" not in saved:
            saved["enabled"] = True
        return saved
    except Exception:
        return None


def save_key(path, record):
    key_path = Path(path)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(json.dumps(record), encoding="utf-8")


def register_body(token):
    return {
        "token": token,
        "engineApi": "1",
        "id": "image",
        "displayName": "Image",
        "version": "1",
        "models": ["image-default"],
        "budget": {
            "maxBudget": 10,
            "budgetDuration": "30d",
            "rpmLimit": 60,
            "tpmLimit": 100000,
        },
        "configSchema": [],
        "dataSchema": [],
    }


def _post(http, url, body, headers):
    attempts = 0
    last_error = None
    while attempts < 15:
        try:
            return http.post(url, json=body, headers=headers, timeout=10.0)
        except httpx.HTTPError as error:
            last_error = error
            attempts += 1
            time.sleep(1)
    raise JoinError("Engine shell did not answer: " + str(last_error))


def register_image(http, shell_url, token):
    response = _post(
        http,
        shell_url.rstrip("/") + "/pipes/register",
        register_body(token),
        {},
    )
    if response.status_code != 200:
        raise JoinError("Register failed with status " + str(response.status_code) + ".")

    body = response.json()
    key = body.get("key")
    engine_base_url = body.get("engineBaseUrl")
    if not isinstance(key, str) or not key:
        raise JoinError("Register did not return a key.")
    if not isinstance(engine_base_url, str) or not engine_base_url:
        raise JoinError("Register did not return the gateway address.")
    return {"key": key, "engineBaseUrl": engine_base_url, "enabled": True}


def mark_ready(http, shell_url, key, health_url):
    response = _post(
        http,
        shell_url.rstrip("/") + "/pipes/ready",
        {"id": "image", "healthUrl": health_url},
        {"Authorization": "Bearer " + key},
    )
    if response.status_code != 200:
        raise JoinError("Ready failed with status " + str(response.status_code) + ".")


def join_image(http, shell_url, token, key_path, health_url):
    saved = load_saved_key(key_path)
    if saved is not None:
        return saved

    if not token or not token.strip():
        raise JoinError("INSTALL_TOKEN is required the first time this pipe starts.")

    saved = register_image(http, shell_url, token.strip())
    save_key(key_path, saved)
    mark_ready(http, shell_url, saved["key"], health_url)
    return saved
