from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Mapping


_KATAKANA_RUN = re.compile(r"[\u30a0-\u30ff\u30fc\u30fb]{2,}")
_SMALL_KANA = str.maketrans("ァィゥェォッャュョヮヵヶ", "アイウエオツヤユヨワカケ")
# OCR drops kana from short names (スル and スバ for スバル), but ordinary words
# also sit one substitution away (スキル, スカル). Three-kana terms therefore
# accept a dropped kana or a look-alike swap (スベル, スパル), not any other swap.
_SHORT_TERM_LENGTH = 3


@dataclass(frozen=True)
class GlossaryEntry:
    source: str
    target: str


class TranslationGlossary:
    """User-editable Japanese terminology shared by OCR and translation."""

    def __init__(self, entries: Iterable[GlossaryEntry] = ()) -> None:
        by_source: dict[str, GlossaryEntry] = {}
        for entry in entries:
            source = entry.source.strip()
            target = entry.target.strip()
            if not source or not target:
                raise ValueError("Glossary source and target values cannot be empty.")
            by_source[source] = GlossaryEntry(source=source, target=target)
        self.entries = tuple(
            sorted(by_source.values(), key=lambda entry: (-len(entry.source), entry.source))
        )
        canonical = json.dumps(
            {entry.source: entry.target for entry in self.entries},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        self.digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @classmethod
    def from_json_file(cls, path: str | None) -> TranslationGlossary:
        if path is None:
            return cls()
        glossary_path = Path(path).expanduser()
        try:
            payload = json.loads(glossary_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ValueError(f"Glossary file does not exist: {glossary_path}") from exc
        except json.JSONDecodeError as exc:
            raise ValueError(f"Glossary file is not valid JSON: {glossary_path}") from exc
        if not isinstance(payload, Mapping):
            raise ValueError("Glossary JSON must be an object of Japanese-to-English terms.")
        entries: list[GlossaryEntry] = []
        for source, target in payload.items():
            if not isinstance(source, str) or not isinstance(target, str):
                raise ValueError("Every glossary source and target must be a string.")
            entries.append(GlossaryEntry(source=source, target=target))
        return cls(entries)

    def relevant_entries(
        self,
        source_text: Iterable[str],
        *,
        include_near_matches: bool = True,
    ) -> tuple[GlossaryEntry, ...]:
        combined = "\n".join(source_text)
        near_sources = (
            {entry.source for entry in self.near_source_matches(combined)}
            if include_near_matches
            else set()
        )
        return tuple(
            entry
            for entry in self.entries
            if entry.source in combined or entry.source in near_sources
        )

    def near_source_matches(self, text: str) -> tuple[GlossaryEntry, ...]:
        """Find one-edit katakana name/term variants likely caused by OCR."""

        return tuple(
            entry
            for entry in self.entries
            if entry.source not in text
            and self._near_term_span(text, entry.source) is not None
        )

    def corroborates_replacement(self, paddle_text: str, manga_text: str) -> bool:
        """Return true when Manga OCR restores a glossary term near-missed by Paddle."""

        return any(
            entry.source in manga_text
            for entry in self.near_source_matches(paddle_text)
        )

    def normalize_source(self, text: str) -> str:
        """Restore configured katakana terms when OCR is exactly one edit away."""

        normalized = text
        for entry in self.entries:
            if entry.source in normalized:
                continue
            replacement_span = self._near_term_span(normalized, entry.source)
            if replacement_span is not None:
                start, end = replacement_span
                normalized = normalized[:start] + entry.source + normalized[end:]
        return normalized

    def missing_targets(self, source_text: str, translated_text: str) -> tuple[str, ...]:
        required = self.relevant_entries([source_text], include_near_matches=True)
        normalized_translation = self._normalized_target(translated_text)
        return tuple(
            entry.target
            for entry in required
            if self._normalized_target(entry.target) not in normalized_translation
        )

    def prompt_block(self, source_text: Iterable[str]) -> str:
        entries = self.relevant_entries(source_text, include_near_matches=True)
        if not entries:
            return ""
        lines = "\n".join(
            f"- {entry.source} => {entry.target}" for entry in entries
        )
        return (
            "Use this terminology exactly when the source refers to it. "
            "OCR may contain a one-character error in a listed katakana term; "
            "use context to restore the listed term, but never insert it when absent:\n"
            f"{lines}\n"
        )

    @staticmethod
    def _is_katakana_term(value: str) -> bool:
        return bool(value) and all(
            "\u30a0" <= character <= "\u30ff" or character in {"ー", "・"}
            for character in value
        )

    @classmethod
    def _near_term_span(cls, text: str, term: str) -> tuple[int, int] | None:
        """Locate the first whole katakana word within one OCR edit of a term.

        Only complete words qualify, so ordinary vocabulary that merely
        contains a near-match (ライバル containing イバル) is never rewritten.
        """
        if len(term) < 3 or not cls._is_katakana_term(term):
            return None
        for start, end in cls._katakana_word_spans(text):
            if cls._is_near_term(text[start:end], term):
                return start, end
        return None

    @staticmethod
    def _katakana_word_spans(text: str) -> Iterator[tuple[int, int]]:
        """Yield each katakana run and, for ・ compounds, each named part."""
        for match in _KATAKANA_RUN.finditer(text):
            yield match.span()
            offset = match.start()
            for part in match.group(0).split("・"):
                if len(part) >= 2 and len(part) < len(match.group(0)):
                    yield offset, offset + len(part)
                offset += len(part) + 1

    @classmethod
    def _is_near_term(cls, word: str, term: str) -> bool:
        if word == term or cls._bounded_edit_distance(word, term, 1) != 1:
            return False
        if len(term) > _SHORT_TERM_LENGTH or len(word) < len(term):
            return True
        return len(word) == len(term) and all(
            cls._look_alike_kana(first, second)
            for first, second in zip(word, term)
            if first != second
        )

    @staticmethod
    def _look_alike_kana(first: str, second: str) -> bool:
        """Kana differing only by size or voicing mark, or sharing a mark (バ/ベ)."""
        first_base, *first_mark = unicodedata.normalize(
            "NFD", first.translate(_SMALL_KANA)
        )
        second_base, *second_mark = unicodedata.normalize(
            "NFD", second.translate(_SMALL_KANA)
        )
        return first_base == second_base or bool(
            first_mark and first_mark == second_mark
        )

    @staticmethod
    def _bounded_edit_distance(first: str, second: str, limit: int) -> int:
        if abs(len(first) - len(second)) > limit:
            return limit + 1
        previous = list(range(len(second) + 1))
        for row_index, first_character in enumerate(first, start=1):
            current = [row_index]
            row_minimum = row_index
            for column_index, second_character in enumerate(second, start=1):
                value = min(
                    current[-1] + 1,
                    previous[column_index] + 1,
                    previous[column_index - 1]
                    + (first_character != second_character),
                )
                current.append(value)
                row_minimum = min(row_minimum, value)
            if row_minimum > limit:
                return limit + 1
            previous = current
        return previous[-1]

    @staticmethod
    def _normalized_target(value: str) -> str:
        return "".join(character.casefold() for character in value if character.isalnum())
