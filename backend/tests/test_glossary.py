import json
import tempfile
import unittest
from pathlib import Path

from pixiv_translate.glossary import GlossaryEntry, TranslationGlossary


class TranslationGlossaryTest(unittest.TestCase):
    def test_loads_terms_and_builds_a_stable_digest(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "glossary.json"
            path.write_text(
                json.dumps({"スバル": "Subaru", "エミリア": "Emilia"}),
                encoding="utf-8",
            )
            first = TranslationGlossary.from_json_file(str(path))
            second = TranslationGlossary.from_json_file(str(path))

        self.assertEqual(first.digest, second.digest)
        self.assertEqual({entry.target for entry in first.entries}, {"Subaru", "Emilia"})

    def test_one_character_katakana_error_is_a_near_match(self) -> None:
        glossary = TranslationGlossary([GlossaryEntry("スバル", "Subaru")])

        matches = glossary.near_source_matches("スベルも私を探してる")

        self.assertEqual([entry.source for entry in matches], ["スバル"])
        self.assertTrue(
            glossary.corroborates_replacement(
                "スベルも私を探してる", "スバルも私を探してる"
            )
        )
        self.assertEqual(
            glossary.normalize_source("スベルも私を探してる"),
            "スバルも私を探してる",
        )

    def test_missing_target_checks_exact_and_near_matched_terms(self) -> None:
        glossary = TranslationGlossary([GlossaryEntry("スバル", "Subaru")])

        self.assertEqual(glossary.missing_targets("スベルを探す", "Find Sven"), ("Subaru",))
        self.assertEqual(glossary.missing_targets("スバルを探す", "Find Subaru"), ())

    def test_invalid_shape_fails_clearly(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "glossary.json"
            path.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must be an object"):
                TranslationGlossary.from_json_file(str(path))


if __name__ == "__main__":
    unittest.main()
