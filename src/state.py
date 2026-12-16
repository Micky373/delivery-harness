"""A tiny JSON-file key/value store, so "already seen" survives a restart.

Writes are atomic (write a temp file, then rename). Fine for one process; this is not a database.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class JsonStore:
    def __init__(self, path: Path | None) -> None:
        """``path=None`` keeps everything in memory (used by tests)."""
        self.path = path
        self._data: dict[str, Any] = {}
        if path is not None and path.exists():
            self._data = json.loads(path.read_text() or "{}")

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def has(self, key: str) -> bool:
        return key in self._data

    def find(self, prefix: str) -> list[Any]:
        """Every stored value whose key starts with ``prefix``."""
        return [v for k, v in self._data.items() if k.startswith(prefix)]

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value
        self._flush()

    def _flush(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w") as handle:
            json.dump(self._data, handle)
        os.replace(tmp, self.path)
