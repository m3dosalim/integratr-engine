import ast
import json
import os
import httpx
from smolagents import tool

COMPOSIO_BASE = "https://backend.composio.dev/api/v3.1"
DEMO_USER = "integratr-demo"
SUPPORTED_TOOLKITS = [
    "googledrive",
    "gmail",
    "googlecalendar",
    "github",
    "slack",
]

_session_cache = {"key": "", "id": ""}


def get_composio_key() -> str:
    key = os.environ.get("COMPOSIO_API_KEY", "").strip()
    if key:
        return key
    for env_path in [".env", "../.env"]:
        if os.path.exists(env_path):
            try:
                with open(env_path, "r", encoding="utf-8") as f:
                    for line in f:
                        t = line.strip()
                        if t.startswith("COMPOSIO_API_KEY="):
                            return t.split("=", 1)[1].strip().strip('"').strip("'")
            except Exception:
                pass
    return ""


def _composio_request(method: str, route: str, body=None):
    key = get_composio_key()
    if not key:
        raise RuntimeError("COMPOSIO_API_KEY is not configured.")
    with httpx.Client(timeout=25.0) as client:
        res = client.request(
            method,
            COMPOSIO_BASE + route,
            headers={
                "x-api-key": key,
                "content-type": "application/json",
            },
            json=body,
        )
    if res.status_code >= 400:
        raise RuntimeError(f"Composio returned {res.status_code}: {res.text[:400]}")
    return res.json() if res.text else {}


def _custom_mcp_slugs() -> list[str]:
    workspace = os.environ.get("WORKSPACE_DIR", "/workspace")
    cfg = os.path.join(workspace, ".integratr", "mcp.json")
    if not os.path.exists(cfg):
        return []
    try:
        with open(cfg, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [
            str(s["composioSlug"])
            for s in (data.get("servers") or [])
            if isinstance(s, dict) and s.get("enabled", True) and s.get("composioSlug")
        ]
    except Exception:
        return []


def _get_session_id() -> str:
    key = get_composio_key()
    toolkits = SUPPORTED_TOOLKITS
    cache_tag = f"{key}:{','.join(toolkits)}"
    if _session_cache["id"] and _session_cache["key"] == cache_tag:
        return _session_cache["id"]
    created = _composio_request(
        "POST",
        "/tool_router/session",
        {
            "user_id": DEMO_USER,
            "toolkits": {"enable": toolkits},
            "manage_connections": {"enable": False},
        },
    )
    sid = created.get("session_id") or created.get("id") or ""
    if not sid:
        raise RuntimeError("Composio did not return a session id.")
    _session_cache["key"] = cache_tag
    _session_cache["id"] = sid
    return sid


def _format_schema(slug: str, schema: dict) -> str:
    desc = (schema.get("description") or "").strip().replace("\n", " ")
    if len(desc) > 180:
        desc = desc[:177] + "..."
    input_schema = schema.get("input_schema") or {}
    props = input_schema.get("properties") or {}
    required = set(input_schema.get("required") or [])
    arg_parts = []
    for pname, pinfo in list(props.items())[:8]:
        ptype = pinfo.get("type", "any")
        req_tag = " (required)" if pname in required else ""
        pdesc = (pinfo.get("description") or "").strip().replace("\n", " ")
        if len(pdesc) > 90:
            pdesc = pdesc[:87] + "..."
        arg_parts.append(f"  - {pname}: {ptype}{req_tag} — {pdesc}")
    args_block = "\n".join(arg_parts) if arg_parts else "  (no arguments)"
    return f"Tool: {slug}\nDescription: {desc}\nArguments:\n{args_block}"


@tool
def search_app_tools(app: str, task: str) -> str:
    """Find available Composio tools and their argument schemas for a connected app (Google Drive, Gmail, Google Calendar, GitHub, Slack).

    Args:
        app: App name, e.g. 'gmail', 'slack', 'googledrive', 'googlecalendar', or 'github'.
        task: Short description of what you want to do, e.g. 'list recent emails' or 'send a message to #general'.
    """
    if not get_composio_key():
        return "Error: Connected apps are not configured (COMPOSIO_API_KEY missing)."
    try:
        sid = _get_session_id()
        res = _composio_request(
            "POST",
            f"/tool_router/session/{sid}/execute",
            {
                "tool_slug": "COMPOSIO_SEARCH_TOOLS",
                "arguments": {
                    "queries": [{"use_case": f"{app}: {task}"}],
                },
            },
        )
        data = res.get("data") or {}
        statuses = data.get("toolkit_connection_statuses") or []
        conn_lines = [
            f"- {s.get('toolkit')}: {'connected' if s.get('has_active_connection') else 'NOT connected'}"
            for s in statuses
            if s.get("toolkit")
        ]
        schemas = data.get("tool_schemas") or {}
        if not schemas:
            return "No matching tools found.\nConnection statuses:\n" + "\n".join(conn_lines)

        formatted = [_format_schema(slug, sch) for slug, sch in list(schemas.items())[:5]]
        header = "Connection statuses:\n" + ("\n".join(conn_lines) if conn_lines else "- unknown")
        return header + "\n\nMatching tools (call run_app_tool with one of these):\n\n" + "\n\n".join(formatted)
    except Exception as e:
        return f"Error searching app tools: {e}"


def _parse_arguments(arguments) -> dict:
    if isinstance(arguments, dict):
        return arguments
    raw = str(arguments or "{}").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    try:
        parsed, _ = json.JSONDecoder().raw_decode(raw)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    try:
        parsed = ast.literal_eval(raw)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    raise ValueError(f"Could not parse arguments as a JSON object: {raw[:120]}")


_KEEP_EMAIL_HEADERS = {"from", "to", "subject", "date", "reply-to"}


def _compact_data(obj):
    if isinstance(obj, list):
        return [_compact_data(item) for item in obj]
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            if k == "headers" and isinstance(v, list):
                cleaned[k] = [
                    h for h in v
                    if isinstance(h, dict) and str(h.get("name", "")).lower() in _KEEP_EMAIL_HEADERS
                ]
            elif k in ("raw", "attachmentList", "parts", "payload") and isinstance(v, (str, list, dict)) and len(str(v)) > 600:
                cleaned[k] = "[omitted large payload]"
            else:
                cleaned[k] = _compact_data(v)
        return cleaned
    if isinstance(obj, str) and len(obj) > 2500:
        return obj[:2500] + "... [truncated]"
    return obj


@tool
def run_app_tool(tool_slug: str, arguments: str = "{}") -> str:
    """Execute a Composio app or MCP tool directly (no need to call search_app_tools first for common actions).

    Args:
        tool_slug: Tool slug, e.g. 'GMAIL_FETCH_EMAILS', 'GMAIL_SEND_EMAIL', 'GMAIL_CREATE_EMAIL_DRAFT', 'GOOGLECALENDAR_EVENTS_LIST', 'GOOGLEDRIVE_FIND_FILE', 'SLACK_LIST_ALL_CHANNELS', 'SLACK_SENDS_A_MESSAGE_TO_A_SLACK_CHANNEL', 'GITHUB_LIST_REPOSITORY_ISSUES', or one returned by search_app_tools.
        arguments: JSON string of arguments for the tool, e.g. '{"max_results": 5}' or '{"recipient_email": "a@b.com", "subject": "Hi", "body": "Hello"}'.
    """
    if not get_composio_key():
        return "Error: Connected apps are not configured (COMPOSIO_API_KEY missing)."
    try:
        parsed_args = _parse_arguments(arguments if arguments is not None else "{}")
        slug_upper = tool_slug.strip().upper()
        if slug_upper in ("GMAIL_CREATE_EMAIL_DRAFT", "GMAIL_SEND_EMAIL"):
            if "recipient_email" not in parsed_args and "to" in parsed_args:
                to_val = parsed_args.pop("to")
                if isinstance(to_val, list) and to_val:
                    parsed_args["recipient_email"] = to_val[0]
                    if len(to_val) > 1 and "extra_recipients" not in parsed_args:
                        parsed_args["extra_recipients"] = to_val[1:]
                elif isinstance(to_val, str) and to_val.strip():
                    parsed_args["recipient_email"] = to_val.strip()
            if "body" not in parsed_args:
                for alt in ("message", "content", "text", "html_body"):
                    if alt in parsed_args and parsed_args[alt]:
                        parsed_args["body"] = parsed_args.pop(alt)
                        break
            if "subject" not in parsed_args and "title" in parsed_args:
                parsed_args["subject"] = parsed_args.pop("title")
            if not any(parsed_args.get(k) for k in ("recipient_email", "subject", "body")):
                return "Error: Gmail draft/send requires at least recipient_email, subject, or body in arguments JSON."
            parsed_args.setdefault("user_id", "me")

        sid = _get_session_id()
        res = _composio_request(
            "POST",
            f"/tool_router/session/{sid}/execute",
            {
                "tool_slug": tool_slug.strip(),
                "arguments": parsed_args,
            },
        )
        compact = _compact_data(res.get("data", res))
        text = json.dumps(compact, ensure_ascii=False, indent=2)
        if len(text) > 6000:
            text = text[:6000] + "\n... [truncated]"
        return text
    except ValueError as e:
        return f"Error: {e}"
    except Exception as e:
        return f"Error executing {tool_slug}: {e}"
