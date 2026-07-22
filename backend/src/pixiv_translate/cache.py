from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .models import TranslationResult


@dataclass(frozen=True)
class CacheEntry:
    content_hash: str
    source_url: str | None
    result: TranslationResult


class ResultCache:
    """Memory-backed and disk-persisted completed translation results."""

    SCHEMA_VERSION = 1

    def __init__(self, directory: str | Path, namespace: str = "default") -> None:
        self.directory = Path(directory)
        self.namespace = namespace
        self._by_content: dict[str, CacheEntry] = {}
        self._by_url: dict[str, CacheEntry] = {}
        self._lock = threading.Lock()

    @staticmethod
    def hash_content(image_bytes: bytes) -> str:
        return hashlib.sha256(image_bytes).hexdigest()

    def get(
        self,
        content_hash: str,
        source_url: str | None,
    ) -> TranslationResult | None:
        with self._lock:
            if source_url:
                entry = self._by_url.get(source_url)
                if entry is not None and entry.content_hash == content_hash:
                    return entry.result.model_copy(deep=True)
            entry = self._by_content.get(content_hash)
            if entry is not None:
                if source_url:
                    self._by_url[source_url] = entry
                return entry.result.model_copy(deep=True)

            entry = self._read_entry(content_hash)
            if entry is None:
                return None
            self._remember(entry, source_url)
            return entry.result.model_copy(deep=True)

    def put(
        self,
        content_hash: str,
        source_url: str | None,
        result: TranslationResult,
    ) -> bool:
        entry = CacheEntry(
            content_hash=content_hash,
            source_url=source_url,
            result=result.model_copy(deep=True),
        )
        with self._lock:
            self._remember(entry, source_url)
            return self._write_entry(entry)

    def _remember(self, entry: CacheEntry, alias_url: str | None = None) -> None:
        self._by_content[entry.content_hash] = entry
        for source_url in (entry.source_url, alias_url):
            if source_url:
                self._by_url[source_url] = entry

    def _cache_path(self, content_hash: str) -> Path:
        scoped_hash = hashlib.sha256(
            f"{self.namespace}\0{content_hash}".encode("utf-8")
        ).hexdigest()
        return self.directory / f"{scoped_hash}.json"

    def _read_entry(self, content_hash: str) -> CacheEntry | None:
        try:
            payload = json.loads(
                self._cache_path(content_hash).read_text(encoding="utf-8")
            )
            if (
                payload.get("schema_version") != self.SCHEMA_VERSION
                or payload.get("namespace") != self.namespace
                or payload.get("content_hash") != content_hash
            ):
                return None
            result = TranslationResult.model_validate(payload.get("result"))
            return CacheEntry(
                content_hash=content_hash,
                source_url=payload.get("source_url"),
                result=result,
            )
        except (OSError, TypeError, ValueError):
            return None

    def _write_entry(self, entry: CacheEntry) -> bool:
        path = self._cache_path(entry.content_hash)
        temporary = path.with_suffix(f".{uuid4().hex}.tmp")
        payload = {
            "schema_version": self.SCHEMA_VERSION,
            "namespace": self.namespace,
            "content_hash": entry.content_hash,
            "source_url": entry.source_url,
            "result": entry.result.model_dump(mode="json"),
        }
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(temporary, path)
            return True
        except OSError:
            return False

