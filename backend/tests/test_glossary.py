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

    def test_ordinary_words_near_a_short_name_are_left_alone(self) -> None:
        glossary = TranslationGlossary([GlossaryEntry("スバル", "Subaru")])

        # Words containing a near-match (ライバル holds イバル, OCR noise スミルビ
        # holds スミル) or one arbitrary swap away (スキル) are not the name.
        for word in (
            "ライバル", "サバイバル", "カーニバル", "バルコニー", "スミルビ",
            "スルー", "バルーン", "スキル", "スカル", "ツバル",
        ):
            with self.subTest(word=word):
                source = f"{word}だ"
                self.assertEqual(glossary.near_source_matches(source), ())
                self.assertEqual(glossary.normalize_source(source), source)
                self.assertEqual(glossary.missing_targets(source, "It is a rival."), ())

    def test_observed_ocr_errors_still_restore_a_short_name(self) -> None:
        glossary = TranslationGlossary([GlossaryEntry("スバル", "Subaru")])

        # Dropped kana (スル, スバ) and look-alike swaps both occur on real pages.
        for misread in ("スル", "スバ", "スパル", "ズバル", "スハル"):
            with self.subTest(misread=misread):
                self.assertEqual(
                    glossary.normalize_source(f"{misread}が来た"), "スバルが来た"
                )

    def test_longer_terms_match_one_edit_across_whole_words(self) -> None:
        glossary = TranslationGlossary(
            [
                GlossaryEntry("エミリア", "Emilia"),
                GlossaryEntry("ナツキ・スバル", "Natsuki Subaru"),
                GlossaryEntry("スバル", "Subaru"),
            ]
        )

        self.assertEqual(glossary.normalize_source("エミリヤさま"), "エミリアさま")
        self.assertEqual(
            glossary.normalize_source("ナツキ・スパルです"), "ナツキ・スバルです"
        )
        # Only a whole word counts; a near-match window inside a longer word does not.
        self.assertEqual(glossary.near_source_matches("エミリヤナ"), ())

    def test_invalid_shape_fails_clearly(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "glossary.json"
            path.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "must be an object"):
                TranslationGlossary.from_json_file(str(path))


if __name__ == "__main__":
    unittest.main()
