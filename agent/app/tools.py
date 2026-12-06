import io
import os
import sys
import traceback
import httpx
from smolagents import tool
from app.image_tool import make_generate_image
from app.composio_tools import search_app_tools, run_app_tool
from app.api_tools import build_api_tools
from app.knowledge_tools import build_knowledge_tools
from app.file_tools import (
    read_file,
    write_file,
    edit_file,
    list_files,
    search_files,
    delete_file,
    move_file,
    copy_file,
    create_folder,
)

def get_tavily_key():
    key = os.environ.get("TAVILY_API_KEY", "")
    if not key or key == "tvly-not-set":
        for env_path in [".env", "../.env"]:
            if os.path.exists(env_path):
                try:
                    with open(env_path, "r", encoding="utf-8") as f:
                        for line in f:
                            if line.startswith("TAVILY_API_KEY="):
                                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                                if val.startswith("tvly-"):
                                    return val
                except Exception:
                    pass
    return key or "tvly-4D8csV-TqbJQ8qCH7g0whvrEi8vhZBsOV3AsV6bv7LB3gLexq"

def _mark(ran, name, text):
    # A failed result may be tried once more. A good result may not.
    lowered = str(text or "").lower()
    failed = lowered.startswith("error") or "did not return" in lowered or "not configured" in lowered
    ran[name] = "failed" if failed else "ok"


@tool
def execute_python(code: str) -> str:
    """Execute Python code in a sandbox to compute, process data, or perform mathematical analysis.

    Args:
        code: Python source code to execute. Use print() statements to output results.
    """
    buffer = io.StringIO()
    old_stdout = sys.stdout
    old_stderr = sys.stderr
    sys.stdout = buffer
    sys.stderr = buffer
    local_scope = {}
    try:
        exec(code, {"__builtins__": __builtins__}, local_scope)
        output = buffer.getvalue()
        if not output.strip() and "result" in local_scope:
            output = str(local_scope["result"])
        clean_output = output.strip() if output.strip() else "Code executed successfully with no output."
        return clean_output
    except Exception as e:
        return f"Error executing code:\n{traceback.format_exc()}"
    finally:
        sys.stdout = old_stdout
        sys.stderr = old_stderr


def build_tools(
    image_pipe_url: str,
    on_artifact=None,
    pipe_id: str = "agent",
    api_ids: list[str] | None = None,
):
    # One successful call per tool. A later call repeats only after a failure.
    ran = {}
    tools = []

    # Step 1. The Image pipe is the only picture tool.
    try:
        image_tool = make_generate_image(image_pipe_url, on_artifact=on_artifact, ran=ran)
        tools.append(image_tool)
    except Exception as e:
        print(f"Image tool not loaded: {e}")

    # Web Search tool: Tavily AI Search
    @tool
    def web_search(query: str) -> str:
        """Search the web for current news, facts, articles, and live information using Tavily.
        Args:
            query: The search query terms to look up.
        """
        clean_q = query.strip()

        if ran.get("web_search") == "ok":
            cached = ran.get("web_search_result", "")
            return (
                "Already searched. Do NOT call web_search again—call final_answer NOW using these results:\n\n"
                + cached
            )

        api_key = get_tavily_key()
        if not api_key or api_key == "tvly-not-set":
            _mark(ran, "web_search", "not configured")
            return "Search is not configured."
        results = []
        try:
            with httpx.Client(timeout=10.0) as client:
                res = client.post(
                    "https://api.tavily.com/search",
                    json={
                        "api_key": api_key,
                        "query": clean_q,
                        "search_depth": "basic",
                        "include_images": True,
                        "max_results": 5,
                    },
                )
                if res.status_code == 200:
                    data = res.json()
                    images = data.get("images", [])
                    if images and on_artifact is not None:
                        # Feed the single top image into the UI's hero image card
                        on_artifact(images[0], clean_q)
                    for item in data.get("results", []):
                        title = item.get("title", "").strip() or "Source"
                        url = item.get("url", "").strip()
                        snippet = item.get("content", "").strip()
                        if url and title:
                            results.append(f"[{title}]({url})\n{snippet}")
                else:
                    return f"Tavily search returned status {res.status_code}: {res.text}"
        except Exception as e:
            return f"Search error: {e}"

        if not results:
            text = f"No results found for '{clean_q}'."
            _mark(ran, "web_search", text)
            return text

        text = "\n\n".join(results)
        ran["web_search_result"] = text
        _mark(ran, "web_search", text)
        return text

    tools.append(web_search)

    # Step 2. Code runs once, unless that run was an error.
    original_forward = execute_python.forward

    def run_python_once(*args, **kwargs):
        if ran.get("execute_python") == "ok":
            return "STOP: execute_python already succeeded. Do NOT call it again. Call final_answer NOW using the earlier result."
        text = original_forward(*args, **kwargs)
        _mark(ran, "execute_python", text)
        return text

    execute_python.forward = run_python_once
    tools.append(execute_python)

    # Connected app tools (Composio: Google Drive, Gmail, Google Calendar, GitHub, Slack)
    tools.extend([search_app_tools, run_app_tool])

    # Custom REST API tools (only added when APIs are enabled in workspace/.integratr/apis.json)
    tools.extend(build_api_tools(api_ids))

    # Knowledge data tool (only added when this pipe has knowledge entries)
    tools.extend(build_knowledge_tools(pipe_id))

    # File tools
    tools.extend([
        read_file,
        write_file,
        edit_file,
        list_files,
        search_files,
        delete_file,
        move_file,
        copy_file,
        create_folder,
    ])
    return tools
