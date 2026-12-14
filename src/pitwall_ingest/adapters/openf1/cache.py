"""On-disk cache of API responses."""

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlencode


class ResponseCache:
    """Stores JSON responses as files, one per request URL.

    Used only for sessions that have finished, whose data no longer changes, so entries
    never expire: delete the folder to start over. Writes are atomic, so an interrupted
    run never leaves a half-written entry.
    """

    def __init__(self, directory: Path) -> None:
        """Create a cache in ``directory`` (made on first write)."""
        self.directory = directory

    @staticmethod
    def key(endpoint: str, params: dict[str, Any]) -> str:
        """Stable key for a request: the same endpoint and params give the same key."""
        query = urlencode(sorted((name, str(value)) for name, value in params.items()))
        return hashlib.sha256(f"{endpoint}?{query}".encode()).hexdigest()

    def _path(self, key: str) -> Path:
        return self.directory / key[:2] / f"{key}.json"

    def get(self, endpoint: str, params: dict[str, Any]) -> list[dict[str, Any]] | None:
        """The cached rows for this request, or None when not cached (or unreadable)."""
        path = self._path(self.key(endpoint, params))
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        rows = entry.get("rows") if isinstance(entry, dict) else None
        return rows if isinstance(rows, list) else None

    def set(self, endpoint: str, params: dict[str, Any], rows: list[dict[str, Any]]) -> None:
        """Store the rows for this request."""
        path = self._path(self.key(endpoint, params))
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {"endpoint": endpoint, "params": params, "rows": rows}
        handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                json.dump(entry, file)
            Path(temporary).replace(path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
