"""Tools shared by the static-graph agents (Planner) and the General template.

deepagents already ships the filesystem tools (``ls``, ``read_file``,
``write_file``, ``edit_file``, ``glob``, ``grep``), so these cover what the
built-ins cannot do: keyword search over local documents, fetching remote
documents, and read-only SQL over a local SQLite database.

``ask_human`` is intentionally not here: it pauses the graph with
``interrupt()``, which is a planner-only capability (see ``planner/tools.py``).
"""

from __future__ import annotations

import sqlite3
import urllib.parse

import httpx
from langchain.tools import tool
from langchain_core.tools import StructuredTool

from workspace import resolve_in_workspace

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
        directory: Root folder to search, relative to the workspace root.
    """
    query_lower = query.lower()
    root = resolve_in_workspace(directory)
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


def _execute_query(
    db_path: str, sql: str, *, allow_project_store: bool
) -> str:
    """Shared implementation of the generic and Judger ``run_query`` tools."""
    from workspace import db_path as project_db_path

    path = resolve_in_workspace(db_path)
    if not allow_project_store and path == project_db_path().resolve():
        return "ERROR: the stigmergy database is available only to the Judger."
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


@tool
def run_query(db_path: str, sql: str) -> str:
    """Run a READ-ONLY SQL query against a local SQLite database.

    The database is opened in read-only mode, so no data can be modified.
    Use this when the gathered documents are stored in structured form and
    need filtering or aggregation. Returns up to 100 rows as text.

    Args:
        db_path: Path to a .db / .sqlite file, relative to the workspace root.
        sql: A SELECT statement, e.g. "SELECT name, size FROM files".
    """
    return _execute_query(db_path, sql, allow_project_store=False)


def _judger_run_query(db_path: str, sql: str) -> str:
    return _execute_query(db_path, sql, allow_project_store=True)


judger_run_query = StructuredTool.from_function(
    func=_judger_run_query,
    name="run_query",
    description=(
        "Run a READ-ONLY SQL query against a local SQLite database, including "
        "the stigmergy project store `.stigmergy/stigmergy.db` (relative to the "
        "workspace root, override with `DB_PATH`); its schema is described in "
        "the system prompt. The database is opened in read-only mode, so no "
        "data can be modified. Returns up to 100 rows as text.\n\n"
        "Args:\n"
        "    db_path: Path to a .db / .sqlite file, relative to the workspace root.\n"
        "    sql: A SELECT statement, e.g. \"SELECT name, size FROM files\"."
    ),
)
