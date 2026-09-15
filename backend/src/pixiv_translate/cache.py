from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from .models import TranslationResult


# Pruning deletes only files named the way this cache writes them, so pointing
# the cache at a shared folder can never remove someone else's images.
_ENTRY_FILE = re.compile(r"([0-9a-f]{64})\.(json|png)")


@dataclass(frozen=True)
class CacheEntry:
    content_hash: str
    variant: str
    source_url: str | None
    result: TranslationResult


@dataclass(frozen=True)
class CachePruneReport:
    obsolete_entries: int = 0
    evicted_entries: int = 0
    freed_bytes: int = 0
    remaining_entries: int = 0
    remaining_bytes: int = 0


@dataclass
class _DiskEntry:
    """The result JSON and optional rendered PNG stored under one cache key."""

    paths: dict[str, Path] = field(default_factory=dict)
    sizes: dict[str, int] = field(default_factory=dict)
    last_used: float = 0.0

    @property
    def size(self) -> int:
        return sum(self.sizes.values())


class ResultCache:
    """Memory-backed and disk-persisted completed translation results."""

    SCHEMA_VERSION = 3

    def __init__(
        self,
        directory: str | Path,
        namespace: str = "default",
        max_bytes: int | None = None,
    ) -> None:
        self.directory = Path(directory)
        self.namespace = namespace
        self.max_bytes = max_bytes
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
            entry = self._lookup(content_hash, source_url, variant)
            if entry is None:
                return None
            self._mark_used(content_hash, variant)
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
            written = self._write_entry(entry)
            if written and self.max_bytes is not None:
                self._evict_over_limit(self._scan())
            return written

    def prune(
        self,
        obsolete_namespace: Callable[[str], bool] | None = None,
    ) -> CachePruneReport:
        """Delete entries no version can read, then enforce ``max_bytes``.

        Entries from another namespace stay unless ``obsolete_namespace``
        rejects them, because restoring a setting makes them readable again.
        """
        with self._lock:
            entries = self._scan()
            obsolete = [
                stem
                for stem, entry in entries.items()
                if not self._may_be_read(entry, obsolete_namespace)
            ]
            freed = sum(self._delete(entries.pop(stem)) for stem in obsolete)
            evicted, evicted_bytes = self._evict_over_limit(entries)
            return CachePruneReport(
                obsolete_entries=len(obsolete),
                evicted_entries=evicted,
                freed_bytes=freed + evicted_bytes,
                remaining_entries=len(entries),
                remaining_bytes=sum(entry.size for entry in entries.values()),
            )

    def _lookup(
        self,
        content_hash: str,
        source_url: str | None,
        variant: str,
    ) -> CacheEntry | None:
        if source_url:
            entry = self._by_url.get((variant, source_url))
            if entry is not None and entry.content_hash == content_hash:
                return entry
        entry = self._by_content.get((variant, content_hash))
        if entry is not None:
            if source_url:
                self._by_url[(variant, source_url)] = entry
            return entry

        entry = self._read_entry(content_hash, variant)
        if entry is not None:
            self._remember(entry, source_url)
        return entry

    def _remember(self, entry: CacheEntry, alias_url: str | None = None) -> None:
        self._by_content[(entry.variant, entry.content_hash)] = entry
        for source_url in (entry.source_url, alias_url):
            if source_url:
                self._by_url[(entry.variant, source_url)] = entry

    def _mark_used(self, content_hash: str, variant: str) -> None:
        """Refresh the result's mtime, which orders size-limit eviction."""
        try:
            os.utime(self._cache_path(content_hash, variant))
        except OSError:
            pass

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

    def _scan(self) -> dict[str, _DiskEntry]:
        """Group this cache's files by key; an unreadable folder yields nothing."""
        entries: dict[str, _DiskEntry] = {}
        try:
            with os.scandir(self.directory) as listing:
                for item in listing:
                    match = _ENTRY_FILE.fullmatch(item.name)
                    if match is None or not item.is_file(follow_symlinks=False):
                        continue
                    stem, kind = match.groups()
                    stat = item.stat(follow_symlinks=False)
                    entry = entries.setdefault(stem, _DiskEntry())
                    entry.paths[kind] = Path(item.path)
                    entry.sizes[kind] = stat.st_size
                    if kind == "json":
                        entry.last_used = stat.st_mtime
        except OSError:
            # Deleting from a partial view could remove the wrong entries.
            return {}
        return entries

    def _may_be_read(
        self,
        entry: _DiskEntry,
        obsolete_namespace: Callable[[str], bool] | None,
    ) -> bool:
        json_path = entry.paths.get("json")
        if json_path is None:
            # A PNG whose result was never written or was already removed.
            return False
        try:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
        except OSError:
            # Locked or briefly unavailable; judge it on the next startup.
            return True
        except ValueError:
            return False
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version") != self.SCHEMA_VERSION
        ):
            return False
        namespace = payload.get("namespace")
        if namespace == self.namespace:
            return True
        return isinstance(namespace, str) and not (
            obsolete_namespace is not None and obsolete_namespace(namespace)
        )

    def _evict_over_limit(self, entries: dict[str, _DiskEntry]) -> tuple[int, int]:
        """Delete least recently used entries until the rest fit ``max_bytes``."""
        if self.max_bytes is None:
            return 0, 0
        total = sum(entry.size for entry in entries.values())
        evicted = freed = 0
        for stem in sorted(entries, key=lambda stem: entries[stem].last_used):
            if total <= self.max_bytes:
                break
            removed = self._delete(entries.pop(stem))
            total -= removed
            freed += removed
            evicted += 1
        return evicted, freed

    @staticmethod
    def _delete(entry: _DiskEntry) -> int:
        """Remove the JSON first; an interrupted removal leaves only an
        orphaned PNG, which the next prune deletes."""
        freed = 0
        for kind in ("json", "png"):
            path = entry.paths.get(kind)
            if path is None:
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                continue
            freed += entry.sizes[kind]
        return freed
