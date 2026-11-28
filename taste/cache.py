"""Caché en disco (`.cache/`, gitignored) para HTTP, Tavily y LLM.

Clave = hash de lo que identifica la petición. Escrituras atómicas con nombre temporal único (dos filas
con la misma URL pueden correr a la vez). No caduca durante el evento; `--no-cache` salta las lecturas.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def key_of(*parts: object) -> str:
    raw = json.dumps(parts, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


class DiskCache:
    def __init__(self, root: Path, read: bool = True, write: bool = True) -> None:
        self.root = root
        self.read = read
        self.write = write

    def _path(self, namespace: str, key: str) -> Path:
        return self.root / namespace / f"{key}.json"

    def get(self, namespace: str, key: str) -> Any | None:
        if not self.read:
            return None
        path = self._path(namespace, key)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.warning("caché corrupta en %s (%s): se ignora", path, type(exc).__name__)
            return None

    def put(self, namespace: str, key: str, value: Any) -> None:
        if not self.write:
            return
        path = self._path(namespace, key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(value, fh, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError as exc:
            log.warning("no se pudo escribir la caché %s (%s)", path, type(exc).__name__)
