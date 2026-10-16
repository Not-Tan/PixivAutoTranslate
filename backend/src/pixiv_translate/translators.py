from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from dataclasses import dataclass, field
from time import perf_counter
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .glossary import TranslationGlossary


@dataclass(frozen=True)
class TranslationTimings:
    total_ms: float = 0.0
    ollama_total_ms: float | None = None
    model_load_ms: float | None = None
    prompt_eval_ms: float | None = None
    eval_ms: float | None = None
    model: str = "mock"
    model_digest: str = "mock"
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    tokens_per_second: float | None = None
    repair_count: int = 0
    prime_ms: float | None = None


@dataclass(frozen=True)
class TranslationOutput:
    texts: list[str]
    timings: TranslationTimings
    errors: dict[int, str] = field(default_factory=dict)


class Translator(Protocol):
    async def translate(self, ordered_text: list[str]) -> TranslationOutput: ...

    async def prewarm(self) -> None: ...

    async def cache_identity(self) -> str: ...


class MockTranslator:
    async def prewarm(self) -> None:
        return None

    async def cache_identity(self) -> str:
        return "mock"

    async def translate(self, ordered_text: list[str]) -> TranslationOutput:
        return TranslationOutput(
            texts=[
                "Demo translation - configure Ollama for real output"
                for _ in ordered_text
            ],
            timings=TranslationTimings(),
        )


class TranslationValidator:
    """Shared English/glossary/length checks; not a semantic accuracy guarantee."""

    glossary: TranslationGlossary
    _JAPANESE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uff66-\uff9f]")
    _ELONGATION = re.compile(r"[\u30fc\u3063\u30c3]")
    _REPEATED_UNIT = re.compile(r"(.{1,3}?)\1+")
    _ENGLISH_TOKEN = re.compile(r"[A-Za-z0-9]")
    _TOFU = re.compile(r"[\u25a1\ufffd]")

    def _deficient_ids(
        self, translated: dict[int, str], source_text: list[str], expected_ids: list[int],
    ) -> list[int]:
        deficient: list[int] = []
        for identifier in expected_ids:
            text = translated.get(identifier, "").strip()
            japanese_count = self._meaningful_japanese_count(source_text[identifier])
            minimum_words = max(1, japanese_count // 5)
            word_count = len(re.findall(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*", text))
            if (
                not text
                or self._JAPANESE.search(text)
                or self._TOFU.search(text)
                or not self._ENGLISH_TOKEN.search(text)
                or self._contains_non_latin_letters(text)
                or word_count < minimum_words
                or self.glossary.missing_targets(source_text[identifier], text)
            ):
                deficient.append(identifier)
        return deficient

    @classmethod
    def _meaningful_japanese_count(cls, text: str) -> int:
        # Repeated sound units and elongation do not require extra English words.
        japanese = cls._ELONGATION.sub("", "".join(cls._JAPANESE.findall(text)))
        return len(cls._REPEATED_UNIT.sub(r"\1", japanese))

    @staticmethod
    def _contains_non_latin_letters(text: str) -> bool:
        return any(
            character.isalpha()
            and not unicodedata.name(character, "").startswith("LATIN ")
            for character in text
        )


class OllamaTranslator(TranslationValidator):
    """Translate Japanese manga through one glossary-aware TranslateGemma model."""

    CONTEXT = 2048
    _MARKER = re.compile(
        r"(?ms)^[ \t]*[\[【](\d+)[\]】][ \t]*:?[ \t]*"
        r"(.*?)(?=^[ \t]*[\[【]\d+[\]】][ \t]*:?[ \t]*|\Z)"
    )
    _ANY_MARKER = re.compile(r"(?m)^[ \t]*[\[【]\d+[\]】]")
    # The chat template renders each user prompt right after this header.
    _GEMMA_USER_HEADER = "<start_of_turn>user\n"
    _GEMMA_USER_TURN = re.compile(r"<start_of_turn>user\n\{\{ ?\.Content ?\}\}")

    def __init__(
        self,
        model: str | None = None,
        *,
        quality_model: str | None = None,
        target_language: str = "English",
        base_url: str = "http://127.0.0.1:11434",
        timeout_seconds: float = 120,
        keep_alive: str = "1m",
        prewarm_enabled: bool = False,
        glossary: TranslationGlossary | None = None,
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme != "http" or parsed.hostname not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            raise ValueError("Ollama URL must be an HTTP loopback address.")
        self.model = (
            quality_model or model or "translategemma:12b-it-q4_K_M"
        ).strip()
        if not self.model:
            raise ValueError("TranslateGemma model name is required.")
        if not keep_alive.strip():
            raise ValueError("Ollama keep_alive cannot be empty.")
        self.target_language = target_language
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.keep_alive = keep_alive.strip()
        self.prewarm_enabled = prewarm_enabled
        self.glossary = glossary or TranslationGlossary()
        self._digest: str | None = None
        # Known once the model's chat template is confirmed to be Gemma's.
        self._instruction_header: str | None = None

    @property
    def prewarm_status(self) -> str:
        return "ready" if self.prewarm_enabled else "on-demand (startup warmup disabled)"

    async def prewarm(self) -> None:
        if self.prewarm_enabled:
            await asyncio.to_thread(self._prewarm_request)

    async def cache_identity(self) -> str:
        if self._digest is None:
            await asyncio.to_thread(self._refresh_model_info)
        if not self._digest:
            raise RuntimeError(
                f'Ollama model "{self.model}" is not installed. '
                f"Run: ollama pull {self.model}"
            )
        return f"{self.model}@{self._digest}|glossary:{self.glossary.digest}"

    async def translate(self, ordered_text: list[str]) -> TranslationOutput:
        if not ordered_text:
            identity = await self.cache_identity()
            return TranslationOutput(
                texts=[],
                timings=TranslationTimings(
                    model=self.model,
                    model_digest=identity.rsplit("@", 1)[-1].split("|", 1)[0],
                ),
            )

        started = perf_counter()
        prime_ms = await self._prime_instructions()
        responses: list[dict] = []
        expected_ids = list(range(len(ordered_text)))
        repair_count = 0
        recovery_error = None

        async def repair(items: list[tuple[int, str]]) -> dict:
            nonlocal recovery_error
            try:
                return await asyncio.to_thread(self._request, items, True)
            except (RuntimeError, OSError) as exc:
                recovery_error = str(exc)
                return {}

        response = await asyncio.to_thread(
            self._request,
            [(index, text) for index, text in enumerate(ordered_text)],
            False,
        )
        responses.append(response)
        parsed = self._parse_available_marked(response, expected_ids)
        if len(expected_ids) == 1 and not parsed:
            candidate = self._parse_single_candidate(response, expected_ids[0])
            if candidate is not None and not self._deficient_ids(
                {expected_ids[0]: candidate},
                ordered_text,
                expected_ids,
            ):
                parsed[expected_ids[0]] = candidate
        deficient = self._deficient_ids(parsed, ordered_text, expected_ids)

        if deficient:
            repair_count += 1
            repair_items = [(index, ordered_text[index]) for index in deficient]
            repair_response = await repair(repair_items)
            responses.append(repair_response)
            repaired = self._parse_available_marked(repair_response, deficient)
            if len(deficient) == 1 and deficient[0] not in repaired:
                candidate = self._parse_single_candidate(
                    repair_response,
                    deficient[0],
                )
                if candidate is not None and not self._deficient_ids(
                    {deficient[0]: candidate},
                    ordered_text,
                    deficient,
                ):
                    repaired[deficient[0]] = candidate
            parsed.update(repaired)

        # Batch repairs can still omit or renumber markers. Resolve only the
        # remaining regions one at a time. With a single source region, an
        # unmarked English answer has exactly one safe destination.
        for identifier in self._deficient_ids(parsed, ordered_text, expected_ids):
            if recovery_error:
                break
            repair_count += 1
            isolated_response = await repair([(identifier, ordered_text[identifier])])
            responses.append(isolated_response)
            candidate = self._parse_single_candidate(
                isolated_response,
                identifier,
            )
            if candidate is not None and not self._deficient_ids(
                {identifier: candidate},
                ordered_text,
                [identifier],
            ):
                parsed[identifier] = candidate

        final_deficient = self._deficient_ids(parsed, ordered_text, expected_ids)
        errors = {
            identifier: recovery_error or "The model returned incomplete or invalid English after recovery. Correct the OCR or retry this region."
            for identifier in final_deficient
        }

        if self._digest is None:
            try:
                await asyncio.to_thread(self._refresh_model_info)
            except RuntimeError:
                pass

        eval_ms = self._sum_milliseconds(responses, "eval_duration")
        output_tokens = self._sum_counts(responses, "eval_count")
        return TranslationOutput(
            texts=[parsed.get(index, "") if index not in errors else "" for index in expected_ids],
            errors=errors,
            timings=TranslationTimings(
                total_ms=(perf_counter() - started) * 1000,
                ollama_total_ms=self._sum_milliseconds(responses, "total_duration"),
                model_load_ms=self._sum_milliseconds(responses, "load_duration"),
                prompt_eval_ms=self._sum_milliseconds(
                    responses, "prompt_eval_duration"
                ),
                eval_ms=eval_ms,
                model=self.model,
                model_digest=self._digest or self.model,
                prompt_tokens=self._sum_counts(responses, "prompt_eval_count"),
                output_tokens=output_tokens,
                tokens_per_second=(
                    output_tokens / (eval_ms / 1000)
                    if output_tokens is not None and eval_ms and eval_ms > 0
                    else None
                ),
                repair_count=repair_count,
                prime_ms=prime_ms,
            ),
        )

    def _request(
        self,
        indexed_text: list[tuple[int, str]],
        repair: bool = False,
    ) -> dict:
        return self._post_json(
            "/api/chat",
            self._quality_payload(indexed_text, repair=repair),
        )

    def _quality_payload(
        self,
        indexed_text: list[tuple[int, str]],
        *,
        repair: bool = False,
    ) -> dict:
        marked = "\n".join(
            f"[{identifier}] {self.glossary.normalize_source(text)}"
            for identifier, text in indexed_text
        )
        completeness = (
            "The previous translation was incomplete or left Japanese characters. "
            if repair
            else ""
        )
        glossary_block = self.glossary.prompt_block(
            text for _identifier, text in indexed_text
        )
        # Everything that varies per request follows the fixed instructions,
        # which lets Ollama reuse them (see _prime_request).
        prompt = (
            f"{self._instructions()} {completeness}{glossary_block}"
            "Please translate the following Japanese "
            f"text into {self.target_language}:\n\n\n{marked}"
        )
        return {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {"temperature": 0, "num_ctx": self.CONTEXT},
        }

    def _instructions(self) -> str:
        """The fixed start of every prompt; per-request text must never enter it."""
        target_code = (
            "en"
            if self.target_language.lower() == "english"
            else self.target_language.lower()
        )
        return (
            f"You are a professional Japanese (ja) to {self.target_language} "
            f"({target_code}) translator. Translate every numbered "
            "region faithfully and completely. Preserve every clause, speaker "
            "intention, name, honorific, sound effect, and tone. Do not summarize, "
            "shorten, invent, or omit information. Transliterate Japanese names "
            "phonetically. Preserve each [number] marker exactly once and place its "
            f"complete {self.target_language} translation after it. "
            f"Produce only the marked {self.target_language} translations, without "
            "explanations or commentary."
        )

    async def _prime_instructions(self) -> float | None:
        if self._instruction_header is None:
            return None
        started = perf_counter()
        primed = await asyncio.to_thread(self._prime_request)
        return (perf_counter() - started) * 1000 if primed else None

    def _prime_request(self) -> bool:
        """Leave Ollama a reusable snapshot of the fixed instructions.

        Gemma's sliding-window cache resumes only from a snapshot taken four
        tokens before the end of an earlier prompt, and page prompts differ
        there. A raw prompt that stops at the instructions puts the snapshot
        inside the prefix every page shares, so a page processes only its own
        text. Each reuse moves the snapshot back a token, so every page primes
        again first; that costs about half a second.
        """
        if self._instruction_header is None:
            return False
        try:
            self._post_json(
                "/api/generate",
                {
                    "model": self.model,
                    "prompt": f"{self._instruction_header}{self._instructions()}",
                    "raw": True,
                    "stream": False,
                    "keep_alive": self.keep_alive,
                    # num_ctx must match page requests, or Ollama reloads the model.
                    "options": {
                        "temperature": 0,
                        "num_ctx": self.CONTEXT,
                        "num_predict": 1,
                    },
                },
            )
        except (OSError, RuntimeError, ValueError):
            # Priming only saves time; every page prompt works without it.
            return False
        return True

    def _prewarm_request(self) -> dict:
        try:
            self._refresh_model_info()
        except RuntimeError:
            pass
        self._prime_request()
        return self._post_json(
            "/api/chat",
            self._quality_payload([(0, "\u6e96\u5099")]),
        )

    @classmethod
    def _parse_marked(
        cls,
        response: dict,
        expected_ids: list[int],
    ) -> dict[int, str]:
        by_id = cls._parse_available_marked(response, expected_ids)
        if set(by_id) != set(expected_ids):
            raise RuntimeError(
                "Translation output must contain every region ID exactly once."
            )
        return by_id

    @classmethod
    def _response_content(cls, response: dict) -> str:
        try:
            content = str(response["message"]["content"]).strip()
        except (KeyError, TypeError) as exc:
            raise RuntimeError("TranslateGemma returned no marked output.") from exc
        if not content:
            raise RuntimeError("TranslateGemma returned an empty response.")
        # Full-width Latin (ＯＫ, ［1］) is valid output, but the typesetting
        # font has no glyphs for it and the marker parser expects ASCII.
        content = unicodedata.normalize("NFKC", content)
        if content.startswith("```") and content.endswith("```"):
            lines = content.splitlines()
            if len(lines) >= 3:
                content = "\n".join(lines[1:-1]).strip()
        return content

    @classmethod
    def _parse_available_marked(
        cls,
        response: dict,
        expected_ids: list[int],
    ) -> dict[int, str]:
        try:
            content = cls._response_content(response)
        except RuntimeError:
            return {}
        matches = list(cls._MARKER.finditer(content))
        expected = set(expected_ids)
        candidates: dict[int, list[str]] = {}
        for match in matches:
            identifier = int(match.group(1))
            text = match.group(2).strip()
            if identifier in expected and text:
                candidates.setdefault(identifier, []).append(text)
        # A duplicate ID is ambiguous. Keep other unique regions and recover
        # the duplicate independently instead of discarding the whole page.
        return {
            identifier: values[0]
            for identifier, values in candidates.items()
            if len(values) == 1
        }

    @classmethod
    def _parse_single_candidate(
        cls,
        response: dict,
        expected_id: int,
    ) -> str | None:
        try:
            content = cls._response_content(response)
        except RuntimeError:
            return None
        parsed = cls._parse_available_marked(response, [expected_id])
        if expected_id in parsed:
            return parsed[expected_id]
        # Never reinterpret a response bearing the wrong marker. Plain output
        # is accepted only because this request contains one source region.
        if cls._ANY_MARKER.search(content):
            return None
        content = re.sub(
            r"(?i)^\s*(?:english\s+translation|translation|english)\s*:\s*",
            "",
            content,
            count=1,
        ).strip()
        return content or None

    def _refresh_model_info(self) -> None:
        payload = self._get_json("/api/tags")
        models = payload.get("models", [])
        if not isinstance(models, list):
            raise RuntimeError("Ollama returned an invalid model list.")
        self._digest = None
        for item in models:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("model") or "")
            digest = str(item.get("digest") or "")
            if name == self.model and digest:
                self._digest = digest
                self._instruction_header = self._detect_instruction_header()
                return
        raise RuntimeError(
            f'Ollama model "{self.model}" is not installed. '
            f"Run: ollama pull {self.model}"
        )

    def _detect_instruction_header(self) -> str | None:
        """Priming must reproduce the exact tokens the chat template writes
        before a prompt; other templates are left unprimed."""
        try:
            template = self._post_json("/api/show", {"model": self.model}).get(
                "template"
            )
        except (OSError, RuntimeError, ValueError):
            return None
        if isinstance(template, str) and self._GEMMA_USER_TURN.search(template):
            return self._GEMMA_USER_HEADER
        return None

    @staticmethod
    def _sum_counts(responses: list[dict], key: str) -> int | None:
        values = [response.get(key) for response in responses]
        counts = [
            int(value)
            for value in values
            if isinstance(value, (int, float)) and value >= 0
        ]
        return sum(counts) if counts else None

    @staticmethod
    def _sum_milliseconds(responses: list[dict], key: str) -> float | None:
        values = [response.get(key) for response in responses]
        durations = [
            float(value) / 1_000_000
            for value in values
            if isinstance(value, (int, float)) and value >= 0
        ]
        return sum(durations) if durations else None

    def _get_json(self, path: str) -> dict:
        request = Request(f"{self.base_url}{path}", method="GET")
        return self._open_json(request)

    def _post_json(self, path: str, payload: dict) -> dict:
        request = Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        return self._open_json(request)

    def _open_json(self, request: Request) -> dict:
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            if exc.code == 404 and "model" in detail.lower():
                raise RuntimeError(
                    f'Ollama model "{self.model}" is not installed. '
                    f"Run: ollama pull {self.model}"
                ) from exc
            raise RuntimeError(
                f"Ollama rejected the request ({exc.code}): {detail}"
            ) from exc
        except URLError as exc:
            raise RuntimeError(
                f"Could not reach Ollama at {self.base_url}: {exc.reason}"
            ) from exc
