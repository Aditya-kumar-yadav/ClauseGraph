"""Relate database connection helpers for single-file `.rl` bundles."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import relate

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "policies.rl"


def fetch_rows(result: Any) -> list[dict[str, Any]]:
    """Normalize a Relate QueryResult or Cursor into a list of row dicts."""
    if hasattr(result, "fetchall"):
        rows = result.fetchall()
        return [dict(r) for r in rows]
    data = result.data() if callable(getattr(result, "data", None)) else getattr(result, "data", None)
    if data is None:
        return []
    return [dict(r) for r in data]


@contextmanager
def open_readonly_db(db_path: Path | str = DEFAULT_DB_PATH) -> Iterator[relate.Database]:
    """Open a `.rl` bundle in read-only mode so serving never mutates the store."""
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"Relate store not found at: {path}")
    db = relate.Database(str(path), read_only=True)
    try:
        yield db
    finally:
        db.close()


@contextmanager
def open_writable_db(db_path: Path | str = DEFAULT_DB_PATH) -> Iterator[relate.Database]:
    """Open a writable `.rl` bundle for ingestion and flush on exit."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = relate.Database(str(path))
    try:
        yield db
        db.flush()
    finally:
        db.close()
