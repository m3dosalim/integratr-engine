import ast
import json
import os
from typing import Any

import httpx
from smolagents import tool


def _config_path() -> str:
    workspace = os.environ.get("WORKSPACE_DIR", "/workspace")
    return os.path.join(workspace, ".integratr", "apis.json")


def load_apis(allowed_ids: list[str] | None = None) -> list[dict[str, Any]]:
    path = _config_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        apis = data.get("apis") or []
        enabled = [a for a in apis if isinstance(a, dict) and a.get("enabled", True)]
        if allowed_ids is not None:
            allowed = set(allowed_ids)
            return [a for a in enabled if str(a.get("id") or "") in allowed]
        return enabled
    except Exception:
        return []


def _parse_dict(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    text = str(raw).strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    try:
        parsed = ast.literal_eval(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    # Support simple key=value pairs (e.g. "url=https://example.com" or "limit=5, state=READY")
    if "=" in text and not text.startswith("{"):
        out: dict[str, Any] = {}
        for part in text.split(","):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            k = k.strip().strip("'\"")
            v = v.strip().strip("'\"")
            if k:
                if v.isdigit():
                    out[k] = int(v)
                elif v.lower() in ("true", "false"):
                    out[k] = v.lower() == "true"
                else:
                    out[k] = v
        if out:
            return out
    return {}


def _trim_nested(obj: Any, depth: int = 0) -> Any:
    if isinstance(obj, list):
        trimmed = [_trim_nested(item, depth + 1) for item in obj[:25]]
        if len(obj) > 25:
            trimmed.append(f"... ({len(obj) - 25} more items)")
        return trimmed
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if depth >= 2 and isinstance(v, (dict, list)) and len(json.dumps(v, default=str)) > 350:
                out[k] = f"[{len(v)} items]" if isinstance(v, list) else "[omitted nested object]"
            elif isinstance(v, str) and len(v) > 1000:
                out[k] = v[:1000] + "... [truncated]"
            else:
                out[k] = _trim_nested(v, depth + 1)
        return out
    return obj


def _format_api_payload(res: httpx.Response) -> str:
    try:
        data = res.json()
    except Exception:
        text = res.text
        return text[:10000] + "\n... [truncated]" if len(text) > 10000 else text

    pretty = json.dumps(data, ensure_ascii=False, indent=2)
    if len(pretty) <= 10000:
        return pretty

    compacted = _trim_nested(data)
    compact_text = json.dumps(compacted, ensure_ascii=False, separators=(",", ":"))
    if len(compact_text) > 12000:
        return compact_text[:12000] + "\n... [truncated]"
    return compact_text


def _build_headers(api: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {"accept": "application/json"}
    auth_type = str(api.get("authType") or "bearer").lower()
    api_key = str(api.get("apiKey") or "").strip()
    if not api_key or auth_type == "none":
        return headers
    if auth_type == "header":
        header_name = str(api.get("headerName") or "x-api-key").strip() or "x-api-key"
        headers[header_name] = api_key
    else:
        headers["Authorization"] = api_key if api_key.startswith("Bearer ") else f"Bearer {api_key}"
    return headers


def build_api_tools(allowed_ids: list[str] | None = None) -> list[Any]:
    apis = load_apis(allowed_ids)
    if not apis:
        return []

    catalog_lines = []
    for a in apis:
        name = str(a.get("name") or "")
        base_url = str(a.get("baseUrl") or "")
        desc = str(a.get("description") or "").strip()
        note = f" — {desc}" if desc else ""
        catalog_lines.append(f"- {name} ({base_url}){note}")
    catalog_text = "\n".join(catalog_lines)

    @tool
    def call_api(
        api_name: str,
        method: str = "GET",
        path: str = "/",
        query: str = "{}",
        body: str = "{}",
    ) -> str:
        """Call a configured custom REST API integration.

        Args:
            api_name: Name of the saved API integration.
            method: HTTP method: GET, POST, PUT, PATCH, or DELETE.
            path: Endpoint path appended to the base URL (e.g. "/v1/scrape" or "/v6/deployments").
            query: Optional query parameters as key=value or single-quoted dict, e.g. "limit=5".
            body: Optional request body for POST/PUT/PATCH as key=value or single-quoted dict, e.g. "url=https://example.com" or "{'url': 'https://example.com'}".
        """
        apis = load_apis(allowed_ids)
        needle = str(api_name or "").strip().lower()
        target = next((a for a in apis if str(a.get("name") or "").strip().lower() == needle), None)
        if not target:
            target = next((a for a in apis if needle and needle in str(a.get("name") or "").lower()), None)
        if not target:
            names = ", ".join(str(a.get("name") or "") for a in apis)
            return f"Error: API '{api_name}' not found. Enabled APIs: {names or 'none'}."

        base_url = str(target.get("baseUrl") or "").rstrip("/")
        clean_path = str(path or "").strip()
        if clean_path.startswith("http://") or clean_path.startswith("https://"):
            url = clean_path
        elif not clean_path or clean_path == "/":
            url = base_url
        else:
            url = f"{base_url}/{clean_path.lstrip('/')}"

        http_method = str(method or "GET").strip().upper()
        if http_method not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"):
            return f"Error: Unsupported HTTP method '{http_method}'."

        headers = _build_headers(target)
        q_params = _parse_dict(query)
        parsed_body = _parse_dict(body)
        json_body = parsed_body if http_method not in ("GET", "HEAD") and parsed_body else None

        try:
            with httpx.Client(timeout=20.0, follow_redirects=True) as client:
                res = client.request(
                    http_method,
                    url,
                    headers=headers,
                    params=q_params or None,
                    json=json_body,
                )
            payload = _format_api_payload(res)
            return f"HTTP {res.status_code}\n{payload}"
        except Exception as e:
            return f"Error calling {api_name} ({http_method} {url}): {e}"

    call_api.description = (
        "Call one of these configured custom REST APIs directly (do NOT substitute web_search or execute_python):\n"
        + catalog_text
    )

    return [call_api]
