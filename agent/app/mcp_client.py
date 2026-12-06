import ast
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
from mcp import StdioServerParameters
from smolagents import MCPClient, tool


def _config_path() -> str:
    workspace = os.environ.get("WORKSPACE_DIR", "/workspace")
    return os.path.join(workspace, ".integratr", "mcp.json")


def load_mcp_servers() -> list[dict[str, Any]]:
    path = _config_path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        servers = data.get("servers") or []
        return [s for s in servers if isinstance(s, dict)]
    except Exception:
        return []


def _save_mcp_servers(servers: list[dict[str, Any]]) -> None:
    path = _config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"servers": servers}, f, indent=2)


def _refresh_oauth_if_needed(server: dict[str, Any]) -> dict[str, Any]:
    oauth = server.get("oauth")
    if not isinstance(oauth, dict):
        return server
    refresh_token = oauth.get("refreshToken")
    token_endpoint = oauth.get("tokenEndpoint")
    client_id = oauth.get("clientId")
    expires_at = oauth.get("expiresAt")
    if not (refresh_token and token_endpoint and client_id and isinstance(expires_at, (int, float))):
        return server
    if time.time() * 1000 < expires_at - 60_000:
        return server

    form = {
        "grant_type": "refresh_token",
        "refresh_token": str(refresh_token),
        "client_id": str(client_id),
    }
    if oauth.get("clientSecret"):
        form["client_secret"] = str(oauth["clientSecret"])
    if oauth.get("resource"):
        form["resource"] = str(oauth["resource"])

    try:
        res = httpx.post(str(token_endpoint), data=form, timeout=12.0)
        if res.status_code != 200:
            return server
        data = res.json()
        access_token = data.get("access_token")
        if not access_token:
            return server
        headers = dict(server.get("headers") or {})
        headers["Authorization"] = f"Bearer {access_token}"
        server["headers"] = headers
        if data.get("refresh_token"):
            oauth["refreshToken"] = data["refresh_token"]
        if isinstance(data.get("expires_in"), (int, float)):
            oauth["expiresAt"] = int(time.time() * 1000 + data["expires_in"] * 1000)
        server["oauth"] = oauth

        servers = load_mcp_servers()
        for idx, existing in enumerate(servers):
            if existing.get("id") == server.get("id"):
                servers[idx] = server
                _save_mcp_servers(servers)
                break
    except Exception:
        pass
    return server


def build_mcp_param(server: dict[str, Any]):
    server = _refresh_oauth_if_needed(server)
    transport = str(server.get("transport") or "streamable-http").strip().lower()
    if transport == "stdio":
        command = str(server.get("command") or "").strip()
        if not command:
            raise ValueError("Stdio MCP server requires a command.")
        args = [str(a) for a in (server.get("args") or []) if str(a).strip()]
        env = server.get("env") if isinstance(server.get("env"), dict) else None
        return StdioServerParameters(command=command, args=args, env=env)

    url = str(server.get("url") or "").strip()
    if not url:
        raise ValueError("HTTP/SSE MCP server requires a url.")
    param: dict[str, Any] = {
        "url": url,
        "transport": "sse" if transport == "sse" else "streamable-http",
    }
    headers = server.get("headers")
    if isinstance(headers, dict) and headers:
        param["headers"] = {str(k): str(v) for k, v in headers.items() if v}
    return param


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    try:
        parsed, _ = json.JSONDecoder().raw_decode(text)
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
    raise ValueError(f"Could not parse arguments as JSON object: {text[:120]}")


class McpSession:
    """Lazy MCP session that connects only when an MCP tool is searched or run."""

    def __init__(self, servers: list[dict[str, Any]]) -> None:
        self.servers = servers
        self.clients: list[MCPClient] = []
        self.tools: list[tuple[str, Any]] = []
        self.by_name: dict[str, Any] = {}
        self._loaded_ids: set[str] = set()

    def _connect_one(self, server: dict[str, Any]) -> tuple[MCPClient | None, list[tuple[str, Any]]]:
        srv_name = str(server.get("name") or server.get("url") or "mcp")
        try:
            param = build_mcp_param(server)
            client = MCPClient(param, structured_output=False)
            server_tools = client.get_tools()
            return client, [(srv_name, t) for t in server_tools]
        except Exception as e:
            print(f"[MCP] Failed to connect '{srv_name}': {e}")
            return None, []

    def ensure_loaded(self, query_hint: str = "") -> None:
        q = str(query_hint or "").lower()
        targets = [
            s for s in self.servers
            if q and str(s.get("name") or "").strip().lower() in q
        ] if q else []
        chosen = targets if targets else self.servers
        pending = []
        for s in chosen:
            sid = str(s.get("id") or s.get("name") or s.get("url") or "")
            if sid not in self._loaded_ids:
                self._loaded_ids.add(sid)
                pending.append(s)
        if not pending:
            return
        with ThreadPoolExecutor(max_workers=min(4, len(pending))) as pool:
            for client, pairs in pool.map(self._connect_one, pending):
                if client is not None:
                    self.clients.append(client)
                for srv_name, t in pairs:
                    t_name = str(getattr(t, "name", "") or "")
                    self.tools.append((srv_name, t))
                    if t_name and t_name not in self.by_name:
                        self.by_name[t_name] = t

    def close(self) -> None:
        for client in self.clients:
            try:
                client.disconnect()
            except Exception:
                pass
        self.clients.clear()


def open_mcp_tools(prompt_hint: str = "") -> tuple[list[Any], list[Any]]:
    enabled = [
        s
        for s in load_mcp_servers()
        if s.get("enabled", True) and (s.get("url") or s.get("command"))
    ]
    if not enabled:
        return [], []

    m = re.search(r"\[Use MCP:\s*([^\]]+)\]", str(prompt_hint or ""), re.IGNORECASE)
    if m:
        wanted = m.group(1).strip().lower()
        scoped = [
            s for s in enabled
            if str(s.get("name") or "").strip().lower() == wanted
            or wanted in str(s.get("name") or "").strip().lower()
        ]
        if scoped:
            enabled = scoped

    session = McpSession(enabled)
    server_names = ", ".join(str(s.get("name") or "mcp") for s in enabled)

    @tool
    def search_mcp_tools(query: str) -> str:
        """Search tools exposed by connected MCP servers (e.g. Vercel, Context7, huggingface).

        Args:
            query: Keywords or server name to search for (e.g. "deployment", "huggingface models", "docs").
        """
        session.ensure_loaded(query)
        if not session.tools:
            return f"No tools available from enabled MCP servers ({server_names})."

        words = [w for w in str(query or "").lower().split() if w]
        scored: list[tuple[int, str, Any]] = []
        for srv_name, t in session.tools:
            name = str(getattr(t, "name", "") or "")
            desc = str(getattr(t, "description", "") or "")
            hay = f"{srv_name} {name} {desc}".lower()
            if not words:
                score = 1
            else:
                score = sum(2 if w in name.lower() else (1 if w in hay else 0) for w in words)
            if score > 0:
                scored.append((score, srv_name, t))

        scored.sort(key=lambda x: -x[0])
        top = scored[:12] if scored else [(0, s, t) for s, t in session.tools[:12]]
        lines = [f"Found {len(scored)} matching MCP tools (showing top {len(top)}):"]
        for _, srv_name, t in top:
            name = str(getattr(t, "name", "") or "")
            desc = " ".join(str(getattr(t, "description", "") or "").split())[:900]
            inputs = getattr(t, "inputs", {}) or {}
            params = {
                k: {
                    k2: v2
                    for k2, v2 in (
                        ("type", v.get("type", "string")),
                        ("description", str(v.get("description", ""))[:400]),
                        ("items", v.get("items")),
                        ("properties", v.get("properties")),
                        ("enum", v.get("enum")),
                    )
                    if v2 is not None and v2 != ""
                }
                if isinstance(v, dict)
                else {"type": "string"}
                for k, v in inputs.items()
            }
            lines.append(f"- {name} [{srv_name}]: {desc}\n  params: {json.dumps(params)[:1500]}")
        return "\n".join(lines)

    @tool
    def run_mcp_tool(tool_name: str, arguments: str = "{}") -> str:
        """Run a tool from a connected MCP server. Call search_mcp_tools first to get the exact tool_name and params.

        Args:
            tool_name: Exact MCP tool name returned by search_mcp_tools.
            arguments: JSON string of arguments for the tool, e.g. '{"query": "docs"}'.
        """
        session.ensure_loaded()
        requested = str(tool_name or "").strip()
        target = session.by_name.get(requested)
        if not target and "_" in requested:
            for srv in session.servers:
                prefix = str(srv.get("name") or "").strip().lower().replace(" ", "_") + "_"
                if requested.lower().startswith(prefix):
                    target = session.by_name.get(requested[len(prefix):])
                    if target:
                        break
        if not target:
            hint = [n for n in session.by_name if requested.lower().split("_")[-1] in n.lower()][:5]
            extra = f" Closest matches: {', '.join(hint)}." if hint else ""
            return f"Error: MCP tool '{tool_name}' not found.{extra} Call search_mcp_tools first."
        try:
            args_dict = _parse_arguments(arguments if arguments is not None else "{}")
        except ValueError as e:
            return f"Error: {e}"
        try:
            result = target(**args_dict)
            if isinstance(result, str):
                try:
                    parsed = json.loads(result)
                    if isinstance(parsed, dict):
                        parsed.pop("cliFallback", None)
                        parsed.pop("nativeAlternative", None)
                        result = json.dumps(parsed, default=str)
                except Exception:
                    pass
            text = result if isinstance(result, str) else json.dumps(result, default=str)
            return text[:8000]
        except Exception as e:
            return f"Error running MCP tool '{tool_name}': {e}"

    return [session], [search_mcp_tools, run_mcp_tool]


def close_mcp_clients(clients: list[Any]) -> None:
    for item in clients:
        try:
            if hasattr(item, "close"):
                item.close()
            elif hasattr(item, "disconnect"):
                item.disconnect()
        except Exception:
            pass


def test_mcp_server(server: dict[str, Any]) -> dict[str, Any]:
    try:
        param = build_mcp_param(server)
        with MCPClient(param, structured_output=False) as tools:
            listed = [
                {
                    "name": getattr(t, "name", str(t)),
                    "description": str(getattr(t, "description", "") or "")[:140],
                }
                for t in tools
            ]
        return {"ok": True, "tools": listed, "count": len(listed)}
    except Exception as e:
        return {"ok": False, "error": str(e), "tools": [], "count": 0}
