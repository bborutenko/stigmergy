"""Basic tools for the planner agent.

In LangChain v1 a tool is just a plain Python function decorated with ``@tool``
from ``langchain.tools``. The argument schema and the description are inferred
automatically from type hints and the docstring — no other boilerplate needed.

For local file work you usually do not even need custom tools: ``create_deep_agent``
already ships built-in ones (``ls``, ``read_file``, ``glob``, ``grep``, ...).
The tools below cover what the built-ins cannot do: keyword search over the
project documents, fetching web pages, and querying a SQLite database.
"""

from __future__ import annotations

import sqlite3
import urllib.parse
from pathlib import Path

import httpx
from langchain.tools import tool
from langgraph.types import interrupt

# Limits keep tool results small enough to fit the model's context window.
MAX_RESULT_CHARS = 8000
MAX_MATCHES = 30

# Directories never scanned by `search`.
SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", "node_modules", ".vscode", ".idea", ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build"}

# Extensions treated as searchable text documents.
DOC_EXTENSIONS = {".md", ".txt", ".rst", ".json", ".yaml", ".yml", ".toml", ".py"}


@tool
def search(query: str, directory: str = ".") -> str:
    """Search local documents for a keyword or phrase.

    Scans text files under `directory` (skipping virtual environments, caches
    and VCS folders) and returns the paths of files that contain the query,
    with a short excerpt of each matching line. Use this first to gather the
    documents relevant to a task, then read them with the built-in read_file.

    Args:
        query: Keyword or phrase to look for (case-insensitive).
        directory: Root folder to search, relative to the project root.
    """
    query_lower = query.lower()
    root = Path(directory)
    if not root.is_dir():
        return f"ERROR: directory not found: {directory}"

    hits: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in DOC_EXTENSIONS:
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        matched = 0
        for lineno, line in enumerate(text.splitlines(), start=1):
            if query_lower in line.lower():
                matched += 1
                if len(hits) < MAX_MATCHES:
                    hits.append(f"{path}:{lineno}: {line.strip()[:200]}")
        if matched:
            hits.append(f"-- {path}: {matched} matching line(s)")
        if sum(len(h) for h in hits) > MAX_RESULT_CHARS:
            break

    if not hits:
        return f"No matches for {query!r} under {directory}."
    return "\n".join(hits)[:MAX_RESULT_CHARS]


@tool
def fetch_url(url: str) -> str:
    """Fetch the text content of a web page or a raw file over HTTP(S).

    Use this to gather documents that live outside the project (articles,
    documentation, APIs returning plain text). HTML tags are stripped, and the
    result is truncated to keep the context window small.

    Args:
        url: Fully qualified URL, e.g. "https://example.com/doc.md".
    """
    if not urllib.parse.urlparse(url).scheme in ("http", "https"):
        return f"ERROR: only http/https URLs are supported, got: {url}"
    try:
        response = httpx.get(url, follow_redirects=True, timeout=30.0)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        return f"ERROR: could not fetch {url}: {exc}"

    content_type = response.headers.get("content-type", "")
    body = response.text
    if "html" in content_type:
        # Very small educational HTML stripper; good enough for planning context.
        import re

        body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", body, flags=re.S | re.I)
        body = re.sub(r"<[^>]+>", " ", body)
        body = re.sub(r"\s+", " ", body)
    return body[:MAX_RESULT_CHARS]


@tool
def run_query(db_path: str, sql: str) -> str:
    """Run a READ-ONLY SQL query against a local SQLite database.

    The database is opened in read-only mode, so no data can be modified.
    Use this when the gathered documents are stored in structured form and
    need filtering or aggregation. Returns up to 100 rows as text.

    Args:
        db_path: Path to a .db / .sqlite file.
        sql: A SELECT statement, e.g. "SELECT name, size FROM files".
    """
    path = Path(db_path)
    if not path.is_file():
        return f"ERROR: database file not found: {db_path}"
    try:
        uri = f"file:{urllib.parse.quote(str(path))}?mode=ro"
        with sqlite3.connect(uri, uri=True) as conn:
            cursor = conn.execute(sql)
            columns = [d[0] for d in cursor.description or []]
            rows = cursor.fetchmany(100)
    except sqlite3.Error as exc:
        return f"ERROR: query failed: {exc}"

    if not rows:
        return "Query returned 0 rows."
    header = " | ".join(columns)
    lines = [header, "-" * len(header)]
    lines += [" | ".join(str(v) for v in row) for row in rows]
    return "\n".join(lines)[:MAX_RESULT_CHARS]

# Clarification tool. `interrupt()` pauses the whole graph and surfaces the
# question to the human; the run resumes with Command(resume=<answer>).
# Requires a checkpointer (MemorySaver in agents.py) to work.
@tool
def ask_human(question: str) -> str:
    """Ask the human a clarifying question and wait for their answer.

    The graph pauses (langgraph interrupt) until a human supplies a reply via
    Command(resume=...). Use this when the task is underspecified and the
    answer would materially change the plan.

    Args:
        question: The question to ask, phrased for a human reader.
    """
    return interrupt(question)