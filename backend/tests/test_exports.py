import json
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient
from PIL import Image

import pixiv_translate.app as app_module
from pixiv_translate.cache import ResultCache
from pixiv_translate.exports import ExportLibrary, ExportUnavailable, source_identity
from pixiv_translate.models import TranslationResult


WORK = "137104895"


class ExportTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.cache = ResultCache(self.temporary.name, namespace="current-settings")
        self.library = ExportLibrary(self.cache)
        self.runtime = patch.object(app_module, "runner", SimpleNamespace(result_cache=self.cache))
        self.runtime.start()
        self.client = TestClient(app_module.app)

    def tearDown(self):
        self.client.close()
        self.runtime.stop()
        self.temporary.cleanup()

    def save(self, page=0, *, work=WORK, variant="model-digest", color="white", partial=False, rendered=True):
        image = BytesIO()
        Image.new("RGB", (40, 60), color).save(image, format="PNG")
        png = image.getvalue()
        source = f"https://i.pximg.net/img-original/img/2026/07/22/00/00/00/{work}_p{page}.jpg"
        result = TranslationResult.model_validate({
            "image_width": 40, "image_height": 60, "source_url": source,
            "rendered_image_available": rendered,
            "regions": [{"id": "region-1", "source_bbox": {"x": 0, "y": 0, "width": .5, "height": .5},
                         "overlay_bbox": {"x": 0, "y": 0, "width": .5, "height": .5},
                         "source_text": "森", "translated_text": "" if partial else "Forest",
                         "translation_status": "failed" if partial else "translated", "confidence": .9}],
        })
        result._rendered_image_bytes = png if rendered else None
        content_hash = self.cache.hash_content(source.encode())
        self.assertTrue(self.cache.put(content_hash, source, result, variant))
        return png, self.cache._cache_path(content_hash, variant)

    def test_source_identity_accepts_original_and_preview_but_not_other_hosts(self):
        for value in (
            f"https://i.pximg.net/img-original/img/x/{WORK}_p2.png",
            f"https://i.pximg.net/c/1200x1200_90_webp/img-master/img/x/{WORK}_p2_master1200.jpg",
        ):
            self.assertEqual(source_identity(value), (WORK, 2))
        for value in (None, "not a url", "https://evil.test/137104895_p2.png", "http://i.pximg.net/img-original/137104895_p2.png",
                      "https://user@i.pximg.net/img-original/137104895_p2.png", "https://i.pximg.net/user-profile/137104895_p2.png"):
            self.assertIsNone(source_identity(value))

    def test_manifest_reports_order_missing_pages_and_partial_translations(self):
        self.save(10)
        self.save(2, partial=True)
        self.save(0)
        self.save(1, work="999")
        payload = self.client.get(f"/v1/exports/{WORK}?expected_pages=12").json()
        self.assertEqual(payload["count"], 3)
        self.assertEqual([page["page_index"] for page in payload["pages"]], [0, 2, 10])
        self.assertEqual(payload["partial_pages"], [2])
        self.assertEqual(payload["missing_pages"], [1, 3, 4, 5, 6, 7, 8, 9, 11])
        self.assertEqual(payload["pages"][0]["filename"], f"pixiv-{WORK}-p001-translated.png")
        self.assertNotIn(self.temporary.name, json.dumps(payload))

    def test_single_png_is_byte_exact_without_touching_cache_or_models(self):
        png, path = self.save(2)
        before = path.read_bytes()
        with patch.object(app_module.pipeline, "cache_identity", side_effect=AssertionError("No model queries")), patch.object(
            app_module.pipeline, "process", side_effect=AssertionError("No translation")
        ):
            response = self.client.get(f"/v1/exports/{WORK}/download?page_index=2")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, png)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertIn(f"pixiv-{WORK}-p003-translated.png", response.headers["content-disposition"])
        self.assertEqual(int(response.headers["content-length"]), len(png))
        self.assertEqual(path.read_bytes(), before)

    def test_zip_survives_restart_and_contains_sorted_pngs_and_honest_readme(self):
        third, _ = self.save(2, partial=True)
        first, _ = self.save(0)
        library = ExportLibrary(ResultCache(self.temporary.name, namespace="current-settings"))
        artifact, name, mime = library.prepare(WORK, expected_pages=4)
        with artifact, ZipFile(artifact) as archive:
            names = archive.namelist()
            self.assertEqual(names, [f"pixiv-{WORK}/pixiv-{WORK}-p001-translated.png",
                                     f"pixiv-{WORK}/pixiv-{WORK}-p003-translated.png", f"pixiv-{WORK}/README.txt"])
            self.assertEqual(archive.read(names[0]), first)
            self.assertEqual(archive.read(names[1]), third)
            note = archive.read(names[2]).decode()
            self.assertIn("Missing pages (of 4): 2, 4", note)
            self.assertIn("Pages with untranslated regions: 3", note)
        self.assertEqual(name, f"pixiv-{WORK}-translated.zip")
        self.assertEqual(mime, "application/zip")

    def test_unknown_page_count_is_never_reported_as_complete(self):
        self.save()
        response = self.client.get(f"/v1/exports/{WORK}/download")
        self.assertEqual(response.status_code, 200)
        with ZipFile(BytesIO(response.content)) as archive:
            self.assertIn("may not be the complete work", archive.read(f"pixiv-{WORK}/README.txt").decode())

    def test_latest_saved_variant_wins_not_most_recent_cache_access(self):
        _, old_path = self.save(variant="old", color="red")
        png, _ = self.save(variant="corrected", color="blue")
        os.utime(old_path, (4_000_000_000, 4_000_000_000))
        self.assertEqual(len(self.library.pages(WORK)), 1)
        response = self.client.get(f"/v1/exports/{WORK}/download?page_index=0")
        self.assertEqual(response.content, png)

    def test_legacy_cache_without_saved_timestamp_is_supported(self):
        _, path = self.save()
        record = json.loads(path.read_text())
        record.pop("saved_at_ns")
        path.write_text(json.dumps(record))
        self.assertEqual(len(self.library.pages(WORK)), 1)

    def test_wrong_namespace_old_schema_missing_png_and_dom_only_are_ignored(self):
        for key, value in (("namespace", "old-pipeline"), ("schema_version", -1)):
            _, path = self.save()
            record = json.loads(path.read_text())
            record[key] = value
            path.write_text(json.dumps(record))
            self.assertEqual(self.library.pages(WORK), [])
        _, path = self.save()
        path.with_suffix(".png").unlink()
        self.assertEqual(self.library.pages(WORK), [])
        self.save(rendered=False)
        self.assertEqual(self.library.pages(WORK), [])

    def test_corrupt_files_are_ignored_and_missing_page_is_actionable(self):
        _, path = self.save()
        path.write_text("{broken")
        self.assertEqual(self.library.pages(WORK), [])
        _, path = self.save()
        png = path.with_suffix(".png")
        png.write_bytes(b"not png!" + png.read_bytes()[8:])
        self.assertEqual(self.library.pages(WORK), [])
        response = self.client.get(f"/v1/exports/{WORK}/download?page_index=4")
        self.assertEqual(response.status_code, 409)
        self.assertIn("Translate the page first", response.json()["detail"])

    def test_changed_or_evicted_page_does_not_silently_make_an_incomplete_zip(self):
        _, path = self.save()
        page = self.library.pages(WORK)[0]
        self.save(color="blue")
        with self.assertRaises(ExportUnavailable):
            self.library.copy_png(page, BytesIO())
        page = self.library.pages(WORK)[0]
        path.with_suffix(".png").unlink()
        with self.assertRaises(ExportUnavailable):
            self.library.copy_png(page, BytesIO())

    def test_size_limit_and_tempfile_cleanup_on_failure(self):
        self.save()
        with patch("pixiv_translate.exports.MAX_EXPORT_BYTES", 1):
            with self.assertRaisesRegex(ExportUnavailable, "512 MiB"):
                self.library.prepare(WORK)
        temporary = tempfile.TemporaryFile(mode="w+b")
        with patch("pixiv_translate.exports.tempfile.TemporaryFile", return_value=temporary), patch.object(
            self.library, "copy_png", side_effect=ExportUnavailable("Changed")
        ):
            with self.assertRaises(ExportUnavailable):
                self.library.prepare(WORK)
        self.assertTrue(temporary.closed)

    def test_validation_rejects_non_numeric_work_and_bad_page_indexes(self):
        for suffix in ("not-a-work", f"{WORK}?expected_pages=-1", f"{WORK}/download?page_index=-1",
                       f"{WORK}/download?page_index=10000", f"{WORK}/download?expected_pages=10001"):
            self.assertEqual(self.client.get(f"/v1/exports/{suffix}").status_code, 422)

    def test_unrelated_websites_cannot_read_the_export_library(self):
        for suffix in ("", "/download"):
            self.assertEqual(self.client.get(f"/v1/exports/{WORK}{suffix}", headers={"Origin": "https://untrusted.example"}).status_code, 403)
        self.assertEqual(self.client.get(f"/v1/exports/{WORK}", headers={"Origin": "chrome-extension://" + "a" * 32}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
