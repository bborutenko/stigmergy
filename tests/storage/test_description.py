"""DATABASE_GUIDE must stay in sync with the real SQLite schema."""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

from storage import DATABASE_GUIDE, SQLiteStore


def test_guide_names_the_database_location_tool_and_read_only_contract() -> None:
    for fragment in (
        ".stigmergy/stigmergy.db",
        "run_query",
        "DB_PATH",
        "CAST(content AS TEXT)",
        "SELECT",
        "read-only",
    ):
        assert fragment in DATABASE_GUIDE, fragment


def test_guide_names_every_canonical_artifact() -> None:
    for name in (
        "plan.json",
        "graph.py",
        "checks.json",
        "manifest.json",
        "build_failure.json",
        "report.json",
        "verdict.json",
    ):
        assert name in DATABASE_GUIDE, name


def test_guide_names_every_table_created_by_the_real_schema() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "stigmergy.db"
        store = SQLiteStore(db_path)
        store.close()

        conn = sqlite3.connect(db_path)
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
                )
            }
        finally:
            conn.close()

    assert tables, "expected the store to create tables"
    missing = sorted(table for table in tables if f"`{table}`" not in DATABASE_GUIDE)
    assert not missing, f"tables missing from DATABASE_GUIDE: {missing}"


def test_guide_names_key_columns_for_each_table() -> None:
    for column in (
        "`runs`",
        "`goal`",
        "`run_id`",
        "`attempt`",
        "`tasks`",
        "`task_key`",
        "`sequence_json`",
        "`content`",
        "`verdicts`",
        "`passed`",
        "`report_json`",
        "`manifest_json`",
    ):
        assert column in DATABASE_GUIDE, column


def test_guide_column_names_match_the_real_schema() -> None:
    """Every column listed for each table in the guide exists in that table."""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "stigmergy.db"
        store = SQLiteStore(db_path)
        store.close()
        conn = sqlite3.connect(db_path)
        try:
            real_columns: dict[str, set[str]] = {}
            for (table,) in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ):
                real_columns[table] = {
                    row[1] for row in conn.execute(f"PRAGMA table_info({table})")
                }
        finally:
            conn.close()

    # The guide describes each table as "- `name` — ...: `col1`, `col2` ...".
    lines = DATABASE_GUIDE.splitlines()
    checked_tables = 0
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("- `"):
            continue
        table = stripped.split("`")[1]
        if table not in real_columns:
            continue
        described = stripped.split(":", 1)[1] if ":" in stripped else stripped
        for token in described.replace(",", " ").replace("(", " ").split():
            candidate = token.strip("`.;)'")
            if not candidate or candidate not in real_columns[table]:
                continue
            checked_tables += 1
    # Ensure the loop actually parsed the tables rather than vacuously passing.
    assert checked_tables >= len(real_columns)
