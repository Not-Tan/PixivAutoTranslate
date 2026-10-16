"""Independent, bounded OCR and pre-render translation cache."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from pathlib import Path
from uuid import uuid4


class StageCache:
    def __init__(self, directory: str | Path, max_bytes: int = 128 * 1024 * 1024):
        self.directory = Path(directory)
        self.max_bytes = max_bytes

    @staticmethod
    def key(*parts: object) -> str:
        return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def path(self, stage: str, key: str) -> Path:
        if stage not in {"ocr", "page"} or not re.fullmatch(r"[a-f0-9]{64}", key):
            raise ValueError("Invalid stage cache key")
        return self.directory / f"{stage}-{key}.json"

    def get(self, stage: str, key: str) -> dict | None:
        path = self.path(stage, key)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("schema") != 1:
                return None
            os.utime(path)
            return data["value"] if isinstance(data.get("value"), dict) else None
        except (OSError, ValueError):
            return None

    def put(self, stage: str, key: str, value: dict) -> None:
        path = self.path(stage, key)
        temporary = path.with_suffix(f".{uuid4().hex}.tmp")
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps({"schema": 1, "value": value}, ensure_ascii=False), encoding="utf-8")
            os.replace(temporary, path)
            entries = []
            for item in self.directory.iterdir():
                if re.fullmatch(r"(?:ocr|page)-[a-f0-9]{64}\.json", item.name) and not item.is_symlink():
                    stat = item.stat()
                    entries.append((stat.st_mtime, stat.st_size, item))
            total = sum(size for _, size, _ in entries)
            for _, size, item in sorted(entries):
                if total <= self.max_bytes:
                    break
                item.unlink(missing_ok=True)
                total -= size
        except OSError:
            logging.getLogger(__name__).warning("Could not persist/prune stage cache", exc_info=True)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
