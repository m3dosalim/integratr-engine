import os
import shutil
from pathlib import Path
from smolagents import tool

WORKSPACE_DIR = os.path.abspath(os.environ.get("WORKSPACE_DIR", "/workspace"))

def _resolve(path: str) -> Path:
    p = str(path or "").strip()
    if not p:
        p = "."
    full = os.path.abspath(os.path.join(WORKSPACE_DIR, p))
    # Safety check: prevent traversal outside workspace
    try:
        common = os.path.commonpath([full, WORKSPACE_DIR])
        if common != WORKSPACE_DIR:
            return Path(WORKSPACE_DIR)
    except Exception:
        return Path(WORKSPACE_DIR)
    return Path(full)

def _rel(path: Path) -> str:
    try:
        rel = os.path.relpath(str(path), WORKSPACE_DIR)
        return "." if rel == "." else rel.replace("\\", "/")
    except Exception:
        return str(path)

@tool
def read_file(file_path: str) -> str:
    """Read the contents of a file (TXT, Markdown, CSV, JSON, Code, PDF, DOCX).
    
    Args:
        file_path: Relative path to the file inside the workspace (e.g. 'notes.txt', 'data.csv').
    """
    target = _resolve(file_path)
    if not target.exists():
        return f"Error: File '{file_path}' does not exist in workspace."
    if target.is_dir():
        return f"Error: '{file_path}' is a directory, not a file. Use list_files instead."

    suffix = target.suffix.lower()

    # Handle PDF
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(str(target))
            pages = []
            for i, page in enumerate(reader.pages):
                text = page.extract_text() or ""
                pages.append(f"--- Page {i + 1} ---\n{text}")
            extracted = "\n".join(pages)
            if not extracted.strip():
                return f"[PDF '{file_path}' has {len(reader.pages)} page(s) but no extractable text was found.]"
            return extracted[:30000] + ("\n... [Truncated for brevity]" if len(extracted) > 30000 else "")
        except Exception as e:
            return f"Error reading PDF '{file_path}': {e}"

    # Handle DOCX
    if suffix == ".docx":
        try:
            import docx
            doc = docx.Document(str(target))
            paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
            extracted = "\n\n".join(paragraphs)
            if not extracted.strip():
                return f"[DOCX '{file_path}' has no extractable text.]"
            return extracted[:30000] + ("\n... [Truncated for brevity]" if len(extracted) > 30000 else "")
        except Exception as e:
            return f"Error reading DOCX '{file_path}': {e}"

    # Handle XLSX
    if suffix == ".xlsx":
        try:
            import openpyxl
            wb = openpyxl.load_workbook(str(target), data_only=True)
            sheets = []
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                rows = [
                    "\t".join("" if cell is None else str(cell) for cell in row)
                    for row in ws.iter_rows(values_only=True)
                ]
                sheets.append(f"## {sheet_name}\n" + "\n".join(rows))
            extracted = "\n\n".join(sheets)
            return extracted[:30000] + ("\n... [Truncated for brevity]" if len(extracted) > 30000 else "")
        except Exception as e:
            return f"Error reading XLSX '{file_path}': {e}"

    # Text / Code / CSV / JSON / Markdown
    try:
        content = target.read_text(encoding="utf-8", errors="replace")
        if len(content) > 30000:
            return content[:30000] + f"\n... [File '{file_path}' truncated: {len(content)} total characters]"
        return content
    except Exception as e:
        return f"Error reading file '{file_path}': {e}"

def _write_docx(target: Path, content: str) -> None:
    import docx
    doc = docx.Document()
    for raw_line in content.replace("\r\n", "\n").split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("### "):
            doc.add_heading(line[4:].strip(), level=3)
        elif line.startswith("## "):
            doc.add_heading(line[3:].strip(), level=2)
        elif line.startswith("# "):
            doc.add_heading(line[2:].strip(), level=1)
        elif line.startswith("- ") or line.startswith("* "):
            doc.add_paragraph(line[2:].strip(), style="List Bullet")
        elif len(line) > 2 and line[0].isdigit() and line[1:3] in (". ", ") "):
            doc.add_paragraph(line[3:].strip(), style="List Number")
        else:
            doc.add_paragraph(line)
    doc.save(str(target))


def _write_pdf(target: Path, content: str) -> None:
    from fpdf import FPDF
    pdf = FPDF()
    pdf.set_margins(15, 15, 15)
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_font("Helvetica", "", 11)
    pdf.add_page()
    width = pdf.epw
    for raw_line in content.replace("\r\n", "\n").split("\n"):
        line = raw_line.strip()
        safe = line.encode("latin-1", "replace").decode("latin-1")
        if not safe:
            pdf.ln(4)
            continue
        pdf.set_x(pdf.l_margin)
        if safe.startswith("### "):
            pdf.set_font("Helvetica", "B", 12)
            pdf.multi_cell(width, 7, safe[4:].strip())
            pdf.ln(1)
        elif safe.startswith("## "):
            pdf.set_font("Helvetica", "B", 14)
            pdf.multi_cell(width, 8, safe[3:].strip())
            pdf.ln(2)
        elif safe.startswith("# "):
            pdf.set_font("Helvetica", "B", 17)
            pdf.multi_cell(width, 9, safe[2:].strip())
            pdf.ln(3)
        elif safe.startswith("- ") or safe.startswith("* "):
            pdf.set_font("Helvetica", "", 11)
            pdf.multi_cell(width, 6, "  - " + safe[2:].strip())
        else:
            pdf.set_font("Helvetica", "", 11)
            pdf.multi_cell(width, 6, safe)
    pdf.output(str(target))


def _write_xlsx(target: Path, content: str) -> None:
    import csv
    import io
    import json
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    stripped = content.strip()
    rows: list[list] = []
    if stripped.startswith("["):
        try:
            data = json.loads(stripped)
            if isinstance(data, list) and data:
                if isinstance(data[0], dict):
                    headers = list(data[0].keys())
                    rows.append(headers)
                    for item in data:
                        if isinstance(item, dict):
                            rows.append([item.get(h, "") for h in headers])
                elif isinstance(data[0], list):
                    rows = data
        except Exception:
            rows = []
    if not rows:
        reader = csv.reader(io.StringIO(content))
        rows = [r for r in reader if any(c.strip() for c in r)]
    for row in rows:
        ws.append(row)
    wb.save(str(target))


@tool
def write_file(file_path: str, content: str) -> str:
    """Create a new file or overwrite an existing file (supports .txt, .md, .docx, .pdf, .xlsx, .csv, .json, .html, code files).

    Args:
        file_path: Relative path to the file (e.g. 'report.pdf', 'notes.docx', 'data.xlsx', 'output.txt').
        content: Text or Markdown content (for .docx/.pdf), CSV or JSON array (for .xlsx), or raw text/code.
    """
    target = _resolve(file_path)
    suffix = target.suffix.lower()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if suffix == ".docx":
            _write_docx(target, content)
        elif suffix == ".pdf":
            _write_pdf(target, content)
        elif suffix == ".xlsx":
            _write_xlsx(target, content)
        else:
            target.write_text(content, encoding="utf-8")
        return f"File '{_rel(target)}' created successfully ({len(content)} characters)."
    except Exception as e:
        return f"Error writing file '{file_path}': {e}"

@tool
def edit_file(file_path: str, old_text: str, new_text: str) -> str:
    """Modify an existing file by replacing exact occurrences of old_text with new_text.
    
    Args:
        file_path: Relative path to the file to modify.
        old_text: The exact string in the file to find and replace.
        new_text: The replacement text.
    """
    target = _resolve(file_path)
    if not target.exists():
        return f"Error: File '{file_path}' does not exist."
    if target.is_dir():
        return f"Error: '{file_path}' is a directory."

    try:
        content = target.read_text(encoding="utf-8", errors="replace")
        if old_text not in content:
            return f"Error: 'old_text' was not found in '{file_path}'."
        updated = content.replace(old_text, new_text, 1)
        target.write_text(updated, encoding="utf-8")
        return f"File '{_rel(target)}' updated successfully."
    except Exception as e:
        return f"Error editing file '{file_path}': {e}"

@tool
def list_files(directory: str = ".") -> str:
    """List all files and folders in a directory.
    
    Args:
        directory: Relative folder path inside workspace (defaults to current root '.').
    """
    target = _resolve(directory)
    if not target.exists():
        return f"Error: Directory '{directory}' does not exist."
    if not target.is_dir():
        return f"Error: '{directory}' is a file, not a directory."

    try:
        items = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        if not items:
            return f"Directory '{_rel(target)}' is empty."

        lines = [f"Contents of '{_rel(target)}':"]
        for item in items:
            if item.is_dir():
                lines.append(f"📁 {item.name}/")
            else:
                size_kb = item.stat().st_size / 1024
                lines.append(f"📄 {item.name} ({size_kb:.1f} KB)")
        return "\n".join(lines)
    except Exception as e:
        return f"Error listing directory '{directory}': {e}"

@tool
def search_files(query: str, directory: str = ".") -> str:
    """Search for files by filename or text content matching the query.
    
    Args:
        query: Search term or keyword.
        directory: Relative folder path to start searching from (defaults to '.').
    """
    target = _resolve(directory)
    if not target.exists():
        return f"Error: Directory '{directory}' does not exist."

    query_lower = query.lower()
    matches = []
    
    for root, dirs, files in os.walk(target):
        # Exclude hidden or common heavy dirs
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("__pycache__", "node_modules")]
        
        for name in files:
            full_path = Path(root) / name
            rel_path = _rel(full_path)
            
            # Match filename
            if query_lower in name.lower():
                matches.append(f"• Name match: {rel_path}")
                continue
                
            # Match content for text/code files
            if full_path.suffix.lower() in (".txt", ".md", ".csv", ".json", ".py", ".js", ".ts", ".html", ".css", ".yaml", ".yml"):
                try:
                    text = full_path.read_text(encoding="utf-8", errors="ignore")
                    if query_lower in text.lower():
                        # Find matching line snippet
                        for line in text.splitlines():
                            if query_lower in line.lower():
                                snippet = line.strip()[:80]
                                matches.append(f"• Content match in {rel_path}: \"{snippet}\"")
                                break
                except Exception:
                    pass

    if not matches:
        return f"No files matching '{query}' found."
    return f"Search results for '{query}':\n" + "\n".join(matches[:25])

@tool
def delete_file(path: str) -> str:
    """Delete a file or empty directory from the workspace.
    
    Args:
        path: Relative path to the file or directory to remove.
    """
    target = _resolve(path)
    if not target.exists():
        return f"Error: '{path}' does not exist."
    if target == Path(WORKSPACE_DIR):
        return "Error: Cannot delete the root workspace directory."

    try:
        if target.is_dir():
            shutil.rmtree(target)
            return f"Directory '{_rel(target)}' deleted successfully."
        else:
            target.unlink()
            return f"File '{_rel(target)}' deleted successfully."
    except Exception as e:
        return f"Error deleting '{path}': {e}"

@tool
def move_file(source_path: str, destination_path: str) -> str:
    """Move or rename a file or directory.
    
    Args:
        source_path: Relative path to existing file or folder.
        destination_path: Relative path to the new location or name.
    """
    src = _resolve(source_path)
    dst = _resolve(destination_path)
    if not src.exists():
        return f"Error: Source '{source_path}' does not exist."
    
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return f"Moved '{_rel(src)}' to '{_rel(dst)}' successfully."
    except Exception as e:
        return f"Error moving '{source_path}' to '{destination_path}': {e}"

@tool
def copy_file(source_path: str, destination_path: str) -> str:
    """Copy a file or directory to a new location.
    
    Args:
        source_path: Relative path to existing file or folder.
        destination_path: Relative path to destination.
    """
    src = _resolve(source_path)
    dst = _resolve(destination_path)
    if not src.exists():
        return f"Error: Source '{source_path}' does not exist."

    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(str(src), str(dst), dirs_exist_ok=True)
        else:
            shutil.copy2(str(src), str(dst))
        return f"Copied '{_rel(src)}' to '{_rel(dst)}' successfully."
    except Exception as e:
        return f"Error copying '{source_path}' to '{destination_path}': {e}"

@tool
def create_folder(folder_path: str) -> str:
    """Create a new folder or directory hierarchy in the workspace.
    
    Args:
        folder_path: Relative path of the folder to create (e.g. 'docs', 'projects/src').
    """
    target = _resolve(folder_path)
    try:
        target.mkdir(parents=True, exist_ok=True)
        return f"Folder '{_rel(target)}' created successfully."
    except Exception as e:
        return f"Error creating folder '{folder_path}': {e}"
