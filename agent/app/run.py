# One smolagents loop. Each turn thinks, then either answers or runs one tool.

import json
import re
import time
from datetime import datetime

from smolagents import (
    ActionStep,
    ChatMessageStreamDelta,
    FinalAnswerStep,
    OpenAIServerModel,
    ToolCall,
    ToolCallingAgent,
    ToolOutput,
)

from app.knowledge_tools import load_pipe_instructions
from app.mcp_client import close_mcp_clients, open_mcp_tools
from app.tools import build_tools


def make_model(gateway_base, key):
    # Step 1. The brain is the Engine alias. The pipe does not call a provider itself.
    base = str(gateway_base or "http://litellm:4000").rstrip("/")
    return OpenAIServerModel(
        model_id="chat-default",
        api_base=base + "/v1",
        api_key=key,
        max_tokens=4096,
    )


AGENT_INSTRUCTIONS = """
Be fast and direct. Every turn, write one short decision sentence, then call ONLY ONE tool (never emit multiple tool calls in the same turn).
Use at most one tool call when possible. Only retry a tool if it returned an error.
As soon as a tool succeeds, immediately call final_answer with the result—never call the same tool again to refine or double-check.
If you can answer directly, call final_answer immediately.
Call generate_image when the user asked for pictures (use n=1..4 for multiple variations, or call it multiple times for different prompts).
Call web_search once only when the user needs a live fact or the news.
Call execute_python once only when the user needs a calculation or code run.
For file and directory management in the workspace:
- Call read_file to inspect files (txt, md, csv, json, code, pdf, docx).
- Call write_file to create new files or overwrite.
- Call edit_file to modify existing files by replacing text.
- Call list_files to browse folders and see file sizes.
- Call search_files to find files by name or search inside their content.
- Call delete_file to remove a file or directory.
- Call move_file to move or rename files.
- Call copy_file to duplicate files.
- Call create_folder to make directories.
After completing the file operation, summarize what was done cleanly with the filename(s) in final_answer.
For connected apps (Google Drive, Gmail, Google Calendar, GitHub, Slack):
- First call search_app_tools(app=..., task=...) to look up the exact tool_slug and argument schema.
- Then call run_app_tool(tool_slug=..., arguments=...) with a JSON object of arguments.
- If an app is marked NOT connected, tell the user to connect it in Connect apps.
For custom REST API integrations (when call_api is available):
- If the prompt says [Use <API>] or names a configured API (like Firecrawl or Vercel), call call_api directly — NEVER substitute web_search or execute_python.
- Once call_api succeeds, immediately call final_answer with the formatted result.
Format final_answer with clean, minimal markdown:
- Never dump raw JSON from API or app responses unless the user explicitly asks.
- Lead with a concise 1-sentence summary (no "Here is…" or "I found…" preamble).
- Then present key details using ONE of:
  a) A short markdown table for structured data (columns max ~4)
  b) A tight bullet list with **Bold label:** value pairs
  c) A fenced code block for code or file content
- Keep it short. Omit internal IDs, noisy fields, pagination metadata.
- Convert Unix timestamps (e.g. 1735000000) to readable dates like "Dec 24, 2024".
- For web/API results: show title, URL as a [link](url), and a 1-line summary. No raw HTML.
- Never mix all three formats in one reply — pick one and be consistent.
""".strip()


def make_agent(
    state,
    on_artifact=None,
    extra_tools=None,
    pipe_id: str = "agent",
    api_ids: list[str] | None = None,
):
    model = make_model(state.gateway_url, state.key)
    tools = build_tools(
        state.image_pipe_url,
        on_artifact=on_artifact,
        pipe_id=pipe_id,
        api_ids=api_ids,
    )
    if extra_tools:
        tools.extend(extra_tools)
    today = datetime.now().strftime("%B %d, %Y")
    custom_instructions = load_pipe_instructions(pipe_id)
    if custom_instructions:
        instructions = (
            f"Today's date is {today}.\n\n"
            "MANDATORY USER INSTRUCTIONS (must be followed strictly in every final_answer, "
            "overriding any general formatting defaults below):\n"
            f"{custom_instructions}\n\n"
            + AGENT_INSTRUCTIONS
            + "\n\nREMINDER: Always apply the MANDATORY USER INSTRUCTIONS above in final_answer."
        )
    else:
        instructions = f"Today's date is {today}.\n" + AGENT_INSTRUCTIONS
    return ToolCallingAgent(
        tools=tools,
        model=model,
        instructions=instructions,
        max_steps=5,
        stream_outputs=True,
    )


def _sse(payload):
    return "data: " + json.dumps(payload) + "\n\n"


def _image_urls(text):
    return re.findall(
        r"(?:data:image/[a-zA-Z0-9+/=;:,]+|https?://[^\s'\"<>]+)",
        text,
    )


def _search_sources(text):
    """Extract markdown links [title](url) from web_search output."""
    return [
        {"url": url, "title": title}
        for title, url in re.findall(r"\[([^\]]+)\]\((https?://[^\)]+)\)", text)
    ]


def _jsonable(value):
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)


def _is_work_tool(name):
    return name not in ("", "final_answer")


# Smolagents injects these internal retry-guard strings into tool output when
# the model tries to call the same tool twice. They are never useful to show.
_INTERNAL_STOP_PREFIXES = (
    "STOP: ",
    "Already done",
    "Task was already completed",
)


def _clean_observation(text: str) -> str:
    """Strip smolagents internal stop messages from tool output."""
    stripped = text.strip()
    for prefix in _INTERNAL_STOP_PREFIXES:
        if stripped.startswith(prefix):
            return ""
    return text


def _usable_thought(text):
    cleaned = str(text or "").strip()
    if cleaned.lower() in ("", "none", "null"):
        return ""
    return cleaned


def _same_text(left, right):
    return " ".join(str(left or "").split()).lower() == " ".join(str(right or "").split()).lower()


def _answer_argument(arguments):
    if isinstance(arguments, dict):
        return str(arguments.get("answer") or arguments.get("result") or "")
    if isinstance(arguments, str):
        return arguments
    return ""


def _decision_sentence(name, already_worked):
    # Used when the model wrote the reply instead of a decision.
    if name == "generate_image":
        return "This needs a picture, so I'll draw it once."
    if name == "web_search":
        return "This needs a live lookup, so I'll search once."
    if name == "execute_python":
        return "This needs a calculation, so I'll run it once."
    if name == "search_app_tools":
        return "I'll check which connected app tool to use."
    if name == "run_app_tool":
        return "I'll run the connected app action now."
    if name == "list_apis":
        return "I'll check the configured API integrations."
    if name == "call_api":
        return "I'll call the API endpoint now."
    if name == "read_knowledge":
        return "I'll check the stored knowledge data."
    if name == "final_answer" and already_worked:
        return "I have the result, so I'll answer."
    return "No tool is needed, so I'll answer directly."


def _read_token_usage(obj) -> tuple[int, int]:
    usage = getattr(obj, "token_usage", None)
    if usage is None:
        return 0, 0
    inp = int(getattr(usage, "input_tokens", 0) or 0)
    out = int(getattr(usage, "output_tokens", 0) or 0)
    return inp, out


def _collect_agent_usage(agent, acc_in: int, acc_out: int) -> dict:
    # Prefer smolagents' monitor totals when available, otherwise use step accumulation.
    monitor = getattr(agent, "monitor", None)
    get_totals = getattr(monitor, "get_total_token_counts", None)
    if callable(get_totals):
        try:
            totals = get_totals()
            m_in = int(getattr(totals, "input_tokens", 0) or 0)
            m_out = int(getattr(totals, "output_tokens", 0) or 0)
            if m_in or m_out:
                return {
                    "inputTokens": m_in,
                    "outputTokens": m_out,
                    "totalTokens": m_in + m_out,
                }
        except Exception:
            pass
    return {
        "inputTokens": acc_in,
        "outputTokens": acc_out,
        "totalTokens": acc_in + acc_out,
    }


def stream_job(state, prompt, pipe_id: str = "agent", api_ids: list[str] | None = None):
    artifacts = []
    queued_artifacts = []

    def on_artifact(url, prompt_text):
        art = {"type": "image", "url": url, "title": prompt_text[:40]}
        if not any(saved["url"] == url for saved in artifacts):
            artifacts.append(art)
            queued_artifacts.append(art)

    mcp_clients, mcp_tools = [], []
    agent = make_agent(
        state,
        on_artifact=on_artifact,
        extra_tools=mcp_tools,
        pipe_id=pipe_id,
        api_ids=api_ids,
    )
    custom_instructions = load_pipe_instructions(pipe_id)
    run_prompt = (
        f"Instructions to follow strictly in final_answer:\n{custom_instructions}\n\nUser request:\n{prompt}"
        if custom_instructions
        else prompt
    )
    step_num = 1
    thought = ""
    final_answer = None
    already_worked = False
    acc_in_tokens = 0
    acc_out_tokens = 0
    # Step 1. The first turn is thinking, before the model has chosen anything.
    yield _sse({"type": "reasoning", "step": step_num, "text": ""})

    try:
        for item in agent.run(run_prompt, stream=True):
            # Flush any pending artifacts from callback
            while queued_artifacts:
                art = queued_artifacts.pop(0)
                yield _sse({"type": "artifact", "artifact": art})

            # Streaming text from the model (the thinking/reasoning)
            if isinstance(item, ChatMessageStreamDelta):
                piece = item.content or ""
                if piece:
                    thought += piece
                continue

            # A tool call was decided
            if isinstance(item, ToolCall):
                name = str(item.name or "")
                model_said = _usable_thought(thought)
                answer_text = _answer_argument(item.arguments) if name == "final_answer" else ""

                # Step 3. Show the decision, then start the tool. A reply is not a decision.
                wrote_the_reply = (not model_said) or _same_text(model_said, answer_text) or (
                    bool(answer_text) and answer_text in model_said
                )
                if wrote_the_reply:
                    thought = _decision_sentence(name, already_worked)
                else:
                    thought = model_said
                if thought.strip():
                    yield _sse({"type": "reasoning", "step": step_num, "text": thought})

                if _is_work_tool(name):
                    already_worked = True
                    yield _sse({
                        "type": "tool",
                        "id": str(item.id or "step-" + str(step_num)),
                        "step": step_num,
                        "name": name,
                        "input": _jsonable(item.arguments or {}),
                        "output": "",
                        "state": "running",
                    })
                continue

            # Tool output came back
            if isinstance(item, ToolOutput):
                # Flush any pending artifacts from callback immediately
                while queued_artifacts:
                    art = queued_artifacts.pop(0)
                    yield _sse({"type": "artifact", "artifact": art})

                call = item.tool_call
                name = str(getattr(call, "name", "") or "")

                if name == "final_answer":
                    final_answer = item.output
                    continue

                if not _is_work_tool(name):
                    continue

                raw_observation = str(item.observation or item.output or "")
                observation = _clean_observation(raw_observation)

                # If the observation was entirely an internal stop message, skip emitting the tool event.
                if not observation and raw_observation:
                    continue

                failed = observation.lower().startswith("error")
                yield _sse({
                    "type": "tool",
                    "id": str(getattr(call, "id", "") or "step-" + str(step_num)),
                    "step": step_num,
                    "name": name,
                    "input": _jsonable(getattr(call, "arguments", {}) or {}),
                    "output": observation[:4000],
                    "state": "output-error" if failed else "output-available",
                })

                # web_search → extract and emit sources
                if name == "web_search":
                    sources = _search_sources(observation)
                    if sources:
                        yield _sse({"type": "sources", "sources": sources})

                # generate_image fallback artifact extraction
                for url in _image_urls(observation):
                    if "http" not in url and "data:image" not in url:
                        continue
                    art = {"type": "image", "url": url, "title": prompt[:40]}
                    if not any(saved["url"] == url for saved in artifacts):
                        artifacts.append(art)
                        yield _sse({"type": "artifact", "artifact": art})
                continue

            # Action step completed (one full agent loop turn)
            if isinstance(item, ActionStep):
                s_in, s_out = _read_token_usage(item)
                acc_in_tokens += s_in
                acc_out_tokens += s_out
                if item.error is not None:
                    for call in item.tool_calls or []:
                        name = str(getattr(call, "name", "") or "")
                        if not _is_work_tool(name):
                            continue
                        yield _sse({
                            "type": "tool",
                            "id": str(getattr(call, "id", "") or "step-" + str(step_num)),
                            "step": step_num,
                            "name": name,
                            "input": _jsonable(getattr(call, "arguments", {}) or {}),
                            "output": str(item.error)[:4000],
                            "state": "output-error",
                        })
                if getattr(item, "is_final_answer", False):
                    continue
                # Step 5. The tool is done and the reply is not. The next turn thinks again.
                step_num += 1
                thought = ""
                yield _sse({"type": "reasoning", "step": step_num, "text": ""})
                continue

            if isinstance(item, FinalAnswerStep):
                s_in, s_out = _read_token_usage(item)
                acc_in_tokens += s_in
                acc_out_tokens += s_out
                if final_answer is None:
                    final_answer = getattr(item, "output", "") or ""

    except Exception as error:
        yield _sse({"type": "error", "message": str(error)})
        return
    finally:
        close_mcp_clients(mcp_clients)

    # Flush any remaining artifacts
    while queued_artifacts:
        art = queued_artifacts.pop(0)
        yield _sse({"type": "artifact", "artifact": art})

    if final_answer is None:
        if artifacts:
            final_answer = "I've generated the requested image for you."
        else:
            final_answer = "Task completed."

    final_text = str(final_answer)
    chunk_size = 24
    for i in range(0, len(final_text), chunk_size):
        yield _sse({"type": "answer_delta", "text": final_text[i:i + chunk_size]})
        time.sleep(0.012)

    usage = _collect_agent_usage(agent, acc_in_tokens, acc_out_tokens)
    yield _sse({"type": "answer", "text": final_text, "artifacts": artifacts, "usage": usage})
    yield _sse({"type": "done"})
