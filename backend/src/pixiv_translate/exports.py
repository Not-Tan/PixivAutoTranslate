"""Read-only exports of persisted PNGs; never invokes the translation pipeline."""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlparse
from zipfile import ZIP_STORED, ZipFile

from .cache import ResultCache


MAX_EXPORT_BYTES = 512 * 1024 * 1024
MAX_EXPORT_PAGES = 1000
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CACHE_NAME = re.compile(r"[0-9a-f]{64}\.json")
_PAGE_NAME = re.compile(r"([1-9][0-9]{0,19})_p([0-9]{1,4})(?:_master[0-9]+)?\.(?:png|jpe?g|webp|gif)", re.I)


class ExportUnavailable(ValueError):
    pass


def source_identity(value: object) -> tuple[str, int] | None:
    if not isinstance(value, str):
        return None
    try:
        url = urlparse(value)
        if url.scheme != "https" or url.hostname != "i.pximg.net" or url.username or url.password or url.port:
            return None
        if not re.match(r"^/(?:c/[^/]+/)?(?:img-original|img-master)/", url.path):
            return None
        match = _PAGE_NAME.fullmatch(url.path.rsplit("/", 1)[-1])
        return (match[1], int(match[2])) if match else None
    except ValueError:
        return None


@dataclass(frozen=True)
class SavedPage:
    work_id: str
    page_index: int
    path: Path
    metadata_digest: str
    size: int
    saved_at: int
    partial: bool

    @property
    def filename(self) -> str:
        return f"pixiv-{self.work_id}-p{self.page_index + 1:03d}-translated.png"

    def public(self) -> dict:
        return {"page_index": self.page_index, "filename": self.filename,
                "size_bytes": self.size, "partial": self.partial}


class ExportLibrary:
    def __init__(self, cache: ResultCache):
        self.cache = cache

    def pages(self, work_id: str) -> list[SavedPage]:
        """Use only this configuration's artifacts, including after a restart.

        Share the cache lock to avoid observing its PNG/JSON replacement halfway
        through a correction. No URLs from metadata are ever fetched.
        """
        selected: dict[int, SavedPage] = {}
        with self.cache._lock:
            for path in self.cache.directory.glob("*.json"):
                if not _CACHE_NAME.fullmatch(path.name) or path.is_symlink():
                    continue
                try:
                    if path.stat().st_size > 4 * 1024 * 1024:
                        continue
                    raw = path.read_bytes()
                    record = json.loads(raw)
                    if not isinstance(record, dict) or record.get("namespace") != self.cache.namespace or record.get("schema_version") != self.cache.SCHEMA_VERSION:
                        continue
                    identity = source_identity(record.get("source_url"))
                    if identity is None or identity[0] != work_id:
                        continue
                    result = record.get("result")
                    if not isinstance(result, dict) or not result.get("rendered_image_available"):
                        continue
                    size = record.get("rendered_image_bytes")
                    png = path.with_suffix(".png")
                    if type(size) is not int or size < len(PNG_SIGNATURE) or png.is_symlink() or png.stat().st_size != size:
                        continue
                    with png.open("rb") as image:
                        if image.read(8) != PNG_SIGNATURE:
                            continue
                    regions = result.get("regions", [])
                    if not isinstance(regions, list) or any(not isinstance(region, dict) for region in regions):
                        continue
                    partial = any(region.get("translation_status") == "failed" or not str(region.get("translated_text", "")).strip() for region in regions)
                    saved_at = record.get("saved_at_ns")
                    if type(saved_at) is not int:
                        saved_at = path.stat().st_mtime_ns
                    page = SavedPage(work_id, identity[1], path, hashlib.sha256(raw).hexdigest(), size, saved_at, partial)
                    previous = selected.get(page.page_index)
                    if previous is None or (page.saved_at, path.name) > (previous.saved_at, previous.path.name):
                        selected[page.page_index] = page
                except (OSError, ValueError, TypeError):
                    continue
        return sorted(selected.values(), key=lambda page: page.page_index)

    def manifest(self, work_id: str, expected_pages: int | None = None) -> dict:
        pages = self.pages(work_id)
        return self.describe(work_id, pages, expected_pages)

    @staticmethod
    def describe(work_id: str, pages: list[SavedPage], expected_pages: int | None) -> dict:
        present = {page.page_index for page in pages}
        missing = sorted(set(range(expected_pages)) - present) if expected_pages else None
        return {
            "protocol_version": 3, "export_version": 1, "work_id": work_id,
            "pages": [page.public() for page in pages], "count": len(pages),
            "expected_pages": expected_pages, "missing_pages": missing,
            "partial_pages": [page.page_index for page in pages if page.partial],
        }

    def copy_png(self, page: SavedPage, target: BinaryIO) -> None:
        # Bound memory to a 1 MiB copy buffer, even for long manga works.
        with self.cache._lock:
            try:
                if page.path.is_symlink() or page.path.with_suffix(".png").is_symlink():
                    raise OSError("Not a regular cache artifact")
                raw = page.path.read_bytes()
                if hashlib.sha256(raw).hexdigest() != page.metadata_digest:
                    raise OSError("Translation was updated")
                with page.path.with_suffix(".png").open("rb") as image:
                    if image.read(8) != PNG_SIGNATURE:
                        raise OSError("Invalid PNG")
                    image.seek(0)
                    remaining = page.size
                    while remaining:
                        block = image.read(min(1024 * 1024, remaining))
                        if not block:
                            raise OSError("Incomplete PNG")
                        target.write(block)
                        remaining -= len(block)
                    if image.read(1):
                        raise OSError("PNG was updated")
            except OSError as exc:
                raise ExportUnavailable("A saved page changed or left the cache. Retry the export; retranslate it if needed.") from exc

    def prepare(self, work_id: str, page_index: int | None = None, expected_pages: int | None = None) -> tuple[BinaryIO, str, str]:
        pages = self.pages(work_id)
        if page_index is not None:
            pages = [page for page in pages if page.page_index == page_index]
        if not pages:
            raise ExportUnavailable("No saved translated PNG is available. Translate the page first with raster rendering enabled, then retry. Older cache revisions are not exported.")
        if len(pages) > MAX_EXPORT_PAGES or sum(page.size for page in pages) > MAX_EXPORT_BYTES:
            raise ExportUnavailable("This export exceeds 1000 pages or 512 MiB. Save individual pages instead.")
        output = tempfile.TemporaryFile(mode="w+b")
        try:
            if page_index is not None:
                self.copy_png(pages[0], output)
                filename, media_type = pages[0].filename, "image/png"
            else:
                folder = f"pixiv-{work_id}"
                with ZipFile(output, "w", compression=ZIP_STORED, allowZip64=True) as archive:
                    for page in pages:
                        with archive.open(f"{folder}/{page.filename}", "w", force_zip64=True) as member:
                            self.copy_png(page, member)
                    manifest = self.describe(work_id, pages, expected_pages)
                    lines = [f"Pixiv artwork {work_id} - saved translated pages", "",
                             f"Included {len(pages)} PNG(s). Filenames use one-based page numbers.",
                             "Only saved pages are exported; this export does not translate missing pages."]
                    if manifest["missing_pages"] is None:
                        lines.append("Total page count is unknown; this may not be the complete work.")
                    else:
                        missing = ", ".join(str(index + 1) for index in manifest["missing_pages"]) or "none"
                        lines.append(f"Missing pages (of {expected_pages}): {missing}")
                    partial = ", ".join(str(index + 1) for index in manifest["partial_pages"]) or "none"
                    lines.extend([f"Pages with untranslated regions: {partial}",
                                  "", "Transfer this ZIP or its extracted PNGs using LocalSend on Windows and iPhone.",
                                  "No cloud upload is performed by this export."])
                    archive.writestr(f"{folder}/README.txt", "\n".join(lines) + "\n")
                filename, media_type = f"pixiv-{work_id}-translated.zip", "application/zip"
            output.seek(0)
            return output, filename, media_type
        except BaseException:
            output.close()
            raise
