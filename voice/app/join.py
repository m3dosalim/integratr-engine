# Join the Engine shell once.
# Port 4100 is only for register and ready. Voice audio never goes through here.

import json
import time
from pathlib import Path

import httpx


class JoinError(Exception):
    def __init__(self, message):
        self.message = message


def load_saved_key(path):
    # Step 1. A missing file means this pipe has not joined yet.
    key_path = Path(path)
    if key_path.exists() is False:
        return None

    # Step 2. Read the key the shell returned the one time it is shown.
    saved = json.loads(key_path.read_text(encoding="utf-8"))
    if not isinstance(saved, dict):
        return None
    if saved.get("key") in (None, "") or saved.get("engineBaseUrl") in (None, ""):
        return None
    if "enabled" not in saved:
        saved["enabled"] = True
    return saved


def save_key(path, record):
    # Step 1. Keep the key on the pipe. The shell will not send it again.
    key_path = Path(path)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_text(json.dumps(record), encoding="utf-8")


def register_body(token):
    # Voice may transcribe, chat, and speak. Those names stay Engine aliases.
    return {
        "token": token,
        "engineApi": "1",
        "id": "voice",
        "displayName": "Voice",
        "version": "1",
        "models": ["transcribe-default", "chat-default", "speech-default"],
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
    # Step 1. The shell may still be starting. Retry only when it cannot be reached.
    attempts = 0
    last_error = None
    while attempts < 15:
        try:
            return http.post(url, json=body, headers=headers, timeout=10.0)
        except httpx.HTTPError as error:
            last_error = error
            attempts = attempts + 1
            time.sleep(1)
    raise JoinError("Engine shell did not answer: " + str(last_error))


def register_voice(http, shell_url, token):
    # Step 1. Ask the shell to mint one key for this pipe.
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
    if not isinstance(key, str) or key == "":
        raise JoinError("Register did not return a key.")
    if not isinstance(engine_base_url, str) or engine_base_url == "":
        raise JoinError("Register did not return the gateway address.")
    return {"key": key, "engineBaseUrl": engine_base_url, "enabled": True}


def mark_ready(http, shell_url, key, health_url):
    # Step 1. Tell the shell this process is up and where to poll health.
    response = _post(
        http,
        shell_url.rstrip("/") + "/pipes/ready",
        {"id": "voice", "healthUrl": health_url},
        {"Authorization": "Bearer " + key},
    )
    if response.status_code != 200:
        raise JoinError("Ready failed with status " + str(response.status_code) + ".")


def join_voice(http, shell_url, token, key_path, health_url):
    # Step 1. Reuse a saved key on restart.
    saved = load_saved_key(key_path)
    if saved is not None:
        return saved

    # Step 2. The first start needs a one-time install token.
    if token is None or token.strip() == "":
        raise JoinError("INSTALL_TOKEN is required the first time this pipe starts.")
    saved = register_voice(http, shell_url, token.strip())
    save_key(key_path, saved)
    mark_ready(http, shell_url, saved["key"], health_url)
    return saved
