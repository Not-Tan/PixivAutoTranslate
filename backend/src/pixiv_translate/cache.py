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
    variant: str
    source_url: str | None
    result: TranslationResult


class ResultCache:
    """Memory-backed and disk-persisted completed translation results."""

    SCHEMA_VERSION = 3

    def __init__(self, directory: str | Path, namespace: str = "default") -> None:
        self.directory = Path(directory)
        self.namespace = namespace
        self._by_content: dict[tuple[str, str], CacheEntry] = {}
        self._by_url: dict[tuple[str, str], CacheEntry] = {}
        self._lock = threading.Lock()

    @staticmethod
    def hash_content(image_bytes: bytes) -> str:
        return hashlib.sha256(image_bytes).hexdigest()

    def get(
        self,
        content_hash: str,
        source_url: str | None,
        variant: str = "default",
    ) -> TranslationResult | None:
        with self._lock:
            if source_url:
                entry = self._by_url.get((variant, source_url))
                if entry is not None and entry.content_hash == content_hash:
                    return entry.result.model_copy(deep=True)
            entry = self._by_content.get((variant, content_hash))
            if entry is not None:
                if source_url:
                    self._by_url[(variant, source_url)] = entry
                return entry.result.model_copy(deep=True)

            entry = self._read_entry(content_hash, variant)
            if entry is None:
                return None
            self._remember(entry, source_url)
            return entry.result.model_copy(deep=True)

    def put(
        self,
        content_hash: str,
        source_url: str | None,
        result: TranslationResult,
        variant: str = "default",
    ) -> bool:
        entry = CacheEntry(
            content_hash=content_hash,
            variant=variant,
            source_url=source_url,
            result=result.model_copy(deep=True),
        )
        with self._lock:
            self._remember(entry, source_url)
            return self._write_entry(entry)

    def _remember(self, entry: CacheEntry, alias_url: str | None = None) -> None:
        self._by_content[(entry.variant, entry.content_hash)] = entry
        for source_url in (entry.source_url, alias_url):
            if source_url:
                self._by_url[(entry.variant, source_url)] = entry

    def _cache_stem(self, content_hash: str, variant: str = "default") -> str:
        return hashlib.sha256(
            f"{self.namespace}\0{variant}\0{content_hash}".encode("utf-8")
        ).hexdigest()

    def _cache_path(self, content_hash: str, variant: str = "default") -> Path:
        return self.directory / f"{self._cache_stem(content_hash, variant)}.json"

    def _artifact_path(self, content_hash: str, variant: str = "default") -> Path:
        return self.directory / f"{self._cache_stem(content_hash, variant)}.png"

    def _read_entry(self, content_hash: str, variant: str) -> CacheEntry | None:
        try:
            payload = json.loads(
                self._cache_path(content_hash, variant).read_text(encoding="utf-8")
            )
            if (
                payload.get("schema_version") != self.SCHEMA_VERSION
                or payload.get("namespace") != self.namespace
                or payload.get("content_hash") != content_hash
                or payload.get("variant") != variant
            ):
                return None
            result = TranslationResult.model_validate(payload.get("result"))
            if result.rendered_image_available:
                expected_bytes = payload.get("rendered_image_bytes")
                if not isinstance(expected_bytes, int) or expected_bytes <= 0:
                    return None
                rendered_image = self._artifact_path(content_hash, variant).read_bytes()
                if len(rendered_image) != expected_bytes:
                    return None
                result._rendered_image_bytes = rendered_image
            return CacheEntry(
                content_hash=content_hash,
                variant=variant,
                source_url=payload.get("source_url"),
                result=result,
            )
        except (OSError, TypeError, ValueError):
            return None

    def _write_entry(self, entry: CacheEntry) -> bool:
        path = self._cache_path(entry.content_hash, entry.variant)
        temporary = path.with_suffix(f".{uuid4().hex}.tmp")
        rendered_image = entry.result._rendered_image_bytes
        artifact_path = self._artifact_path(entry.content_hash, entry.variant)
        artifact_temporary = artifact_path.with_suffix(f".{uuid4().hex}.tmp")
        if entry.result.rendered_image_available and not rendered_image:
            return False
        payload = {
            "schema_version": self.SCHEMA_VERSION,
            "namespace": self.namespace,
            "content_hash": entry.content_hash,
            "variant": entry.variant,
            "source_url": entry.source_url,
            "result": entry.result.model_dump(mode="json"),
            "rendered_image_bytes": (
                len(rendered_image) if rendered_image is not None else None
            ),
        }
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            if rendered_image is not None:
                artifact_temporary.write_bytes(rendered_image)
                os.replace(artifact_temporary, artifact_path)
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(temporary, path)
            return True
        except OSError:
            return False
        finally:
            for unfinished in (temporary, artifact_temporary):
                try:
                    unfinished.unlink(missing_ok=True)
                except OSError:
                    pass
