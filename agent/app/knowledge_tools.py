import json
import os
import re
from pathlib import Path
from typing import Any

from smolagents import tool


def _knowledge_root() -> str:
    workspace = os.path.abspath(os.environ.get("WORKSPACE_DIR", "/workspace"))
    return os.path.abspath(os.path.join(workspace, ".integratr", "knowledge"))


def _safe_join(root: str, rel_path: str) -> Path | None:
    rel = str(rel_path or "").strip().lstrip("/\\")
    if not rel:
        return None
    full = os.path.abspath(os.path.join(root, rel))
    try:
        if os.path.commonpath([full, root]) != root:
            return None
    except ValueError:
        return None
    return Path(full)


def _read_index() -> dict[str, Any]:
    path = os.path.join(_knowledge_root(), "index.json")
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_pipe_instructions(pipe_id: str = "agent") -> str:
    section = _read_index().get(pipe_id or "agent")
    if not isinstance(section, dict):
        return ""
    return str(section.get("instructions") or "").strip()


def load_pipe_data(pipe_id: str = "agent") -> list[dict[str, Any]]:
    section = _read_index().get(pipe_id or "agent")
    if not isinstance(section, dict):
        return []
    items = section.get("data") or []
    return [item for item in items if isinstance(item, dict) and item.get("name")]


def load_agent_instructions() -> str:
    return load_pipe_instructions("agent")


def load_agent_data() -> list[dict[str, Any]]:
    return load_pipe_data("agent")


def extract_document_text(raw_rel_path: str, text_rel_path: str) -> tuple[bool, str]:
    """Extract plain text once from a raw uploaded document and cache it as .txt."""
    root = _knowledge_root()
    raw_path = _safe_join(root, raw_rel_path)
    text_path = _safe_join(root, text_rel_path)
    if raw_path is None or text_path is None:
        return False, "Invalid knowledge path."
    if not raw_path.exists():
        return False, f"File not found: {raw_rel_path}"

    suffix = raw_path.suffix.lower()
    extracted = ""
    try:
        if suffix == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(str(raw_path))
            pages = []
            for i, page in enumerate(reader.pages):
                body = page.extract_text() or ""
                if body.strip():
                    pages.append(f"--- Page {i + 1} ---\n{body.strip()}")
            extracted = "\n\n".join(pages)
        elif suffix in (".docx", ".doc"):
            import docx

            doc = docx.Document(str(raw_path))
            paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
            extracted = "\n\n".join(paragraphs)
        else:
            extracted = raw_path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        return False, f"Failed to extract {raw_path.name}: {exc}"

    text_path.parent.mkdir(parents=True, exist_ok=True)
    text_path.write_text(extracted, encoding="utf-8")
    return True, f"Extracted {len(extracted)} characters."


def _match_sections(text: str, query: str, limit: int = 8000) -> str:
    clean_text = text.strip()
    if not clean_text:
        return "(Empty knowledge item.)"
    if not query.strip() or len(clean_text) <= 4500:
        return clean_text[:limit]

    words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) >= 2]
    if not words:
        return clean_text[:limit]

    blocks = [b.strip() for b in re.split(r"\n{2,}", clean_text) if b.strip()]
    if len(blocks) <= 1:
        lines = clean_text.splitlines()
        blocks = ["\n".join(lines[i : i + 25]) for i in range(0, len(lines), 25)]

    scored = []
    for block in blocks:
        lower = block.lower()
        score = sum(1 for w in words if w in lower)
        if score > 0:
            scored.append((score, block))

    if not scored:
        return clean_text[:limit]

    scored.sort(key=lambda pair: pair[0], reverse=True)
    chosen = []
    total = 0
    for _, block in scored:
        if total + len(block) + 2 > limit:
            break
        chosen.append(block)
        total += len(block) + 2
    return "\n\n".join(chosen) if chosen else clean_text[:limit]


def build_knowledge_tools(pipe_id: str = "agent") -> list:
    target_pipe = (pipe_id or "agent").strip() or "agent"
    items = load_pipe_data(target_pipe)
    if not items:
        return []

    catalog_lines = [
        f"- {item['name']} ({item.get('summary') or item.get('kind', 'data')})"
        for item in items
    ]
    catalog_text = "\n".join(catalog_lines)

    @tool
    def read_knowledge(name: str, query: str = "") -> str:
        """Read reference data or uploaded knowledge files configured for this Pipe.
        Only call this when the user's question needs information from one of the items below.

        Args:
            name: Name (or partial name) of the knowledge item to read.
            query: Optional keywords to focus on the most relevant sections inside large documents.
        """
        current_items = load_pipe_data(target_pipe)
        if not current_items:
            return "No knowledge items are currently configured."

        needle = str(name or "").strip().lower()
        target = None
        for item in current_items:
            if item["name"].lower() == needle:
                target = item
                break
        if target is None and needle:
            for item in current_items:
                if needle in item["name"].lower():
                    target = item
                    break
        if target is None and len(current_items) == 1:
            target = current_items[0]

        if target is None:
            names = ", ".join(item["name"] for item in current_items)
            return f"Knowledge item '{name}' not found. Available items: {names}"

        root = _knowledge_root()
        text_path = _safe_join(root, str(target.get("textFile") or ""))
        if text_path is None:
            return f"Error: invalid path for '{target['name']}'."

        if not text_path.exists() and target.get("rawFile"):
            ok, msg = extract_document_text(
                str(target["rawFile"]), str(target["textFile"])
            )
            if not ok:
                return msg

        if not text_path.exists():
            return f"Knowledge item '{target['name']}' has no readable text content."

        content = text_path.read_text(encoding="utf-8", errors="replace")
        result = _match_sections(content, str(query or ""))
        return f"[{target['name']}]\n{result}"

    read_knowledge.description = (
        "Read reference data or uploaded files stored in Agent Knowledge. "
        "Only call this when the request relates to these items:\n"
        f"{catalog_text}"
    )

    return [read_knowledge]
