from __future__ import annotations

import asyncio
import json
import math
import re
from dataclasses import dataclass
from time import perf_counter
from typing import Literal, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


TranslationMode = Literal["fast", "quality"]


@dataclass(frozen=True)
class TranslationTimings:
    total_ms: float = 0.0
    ollama_total_ms: float | None = None
    model_load_ms: float | None = None
    prompt_eval_ms: float | None = None
    eval_ms: float | None = None
    mode: TranslationMode = "fast"
    model: str = "mock"
    model_digest: str = "mock"
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    tokens_per_second: float | None = None


@dataclass(frozen=True)
class TranslationOutput:
    texts: list[str]
    timings: TranslationTimings


class Translator(Protocol):
    async def translate(
        self,
        ordered_text: list[str],
        translation_mode: TranslationMode = "fast",
    ) -> TranslationOutput: ...

    async def prewarm(self) -> None: ...

    async def cache_identity(self, translation_mode: TranslationMode) -> str: ...


class MockTranslator:
    async def prewarm(self) -> None:
        return None

    async def cache_identity(self, translation_mode: TranslationMode) -> str:
        return f"{translation_mode}:mock"

    async def translate(
        self,
        ordered_text: list[str],
        translation_mode: TranslationMode = "fast",
    ) -> TranslationOutput:
        return TranslationOutput(
            texts=[
                "Demo translation - configure Ollama for real output"
                for _ in ordered_text
            ],
            timings=TranslationTimings(mode=translation_mode),
        )


class OllamaTranslator:
    """Fast structured and quality template translation through local Ollama."""

    FAST_CONTEXT = 2048
    FAST_NUM_PREDICT = 256
    _QUALITY_MARKER = re.compile(r"(?ms)^\[(\d+)]\s*(.*?)(?=^\[\d+]|\Z)")

    def __init__(
        self,
        model: str | None = None,
        *,
        fast_model: str | None = None,
        quality_model: str | None = None,
        target_language: str = "English",
        base_url: str = "http://127.0.0.1:11434",
        timeout_seconds: float = 120,
        keep_alive: str = "30m",
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Ollama URL must be an HTTP loopback address.")
        legacy_model = (model or "").strip()
        self.fast_model = (fast_model or legacy_model or "qwen2.5:1.5b-instruct-q4_K_M").strip()
        self.quality_model = (quality_model or legacy_model or "translategemma:4b").strip()
        if not self.fast_model or not self.quality_model:
            raise ValueError("Fast and Quality Ollama model names are required.")
        if not keep_alive.strip():
            raise ValueError("Ollama keep_alive cannot be empty.")
        self.model = self.fast_model  # compatibility for older callers
        self.target_language = target_language
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.keep_alive = keep_alive.strip()
        self._digests: dict[str, str] = {}

    async def prewarm(self) -> None:
        """Only Fast mode is loaded at startup; Quality remains opt-in."""
        await asyncio.to_thread(self._prewarm_request)

    async def cache_identity(self, translation_mode: TranslationMode) -> str:
        model = self._model_for(translation_mode)
        if model not in self._digests:
            await asyncio.to_thread(self._refresh_model_digests)
        digest = self._digests.get(model)
        if not digest:
            raise RuntimeError(
                f'Ollama model "{model}" is not installed. Run: ollama pull {model}'
            )
        return f"{translation_mode}:{model}@{digest}"

    async def translate(
        self,
        ordered_text: list[str],
        translation_mode: TranslationMode = "fast",
    ) -> TranslationOutput:
        model = self._model_for(translation_mode)
        if not ordered_text:
            identity = await self.cache_identity(translation_mode)
            return TranslationOutput(
                texts=[],
                timings=TranslationTimings(
                    mode=translation_mode,
                    model=model,
                    model_digest=identity.rsplit("@", 1)[-1],
                ),
            )
        started = perf_counter()
        try:
            response = await (
                asyncio.to_thread(self._request, ordered_text)
                if translation_mode == "fast"
                else asyncio.to_thread(self._request, ordered_text, translation_mode)
            )
        except RuntimeError as exc:
            if "not found" in str(exc).lower() or "404" in str(exc):
                raise RuntimeError(
                    f'Ollama model "{model}" is not installed. Run: ollama pull {model}'
                ) from exc
            raise

        texts = (
            self._parse_fast(response, len(ordered_text))
            if translation_mode == "fast"
            else self._parse_quality(response, len(ordered_text))
        )
        prompt_tokens = self._nonnegative_int(response.get("prompt_eval_count"))
        output_tokens = self._nonnegative_int(response.get("eval_count"))
        eval_ms = self._nanoseconds_to_milliseconds(response.get("eval_duration"))
        tokens_per_second = (
            output_tokens / (eval_ms / 1000)
            if output_tokens is not None and eval_ms and eval_ms > 0
            else None
        )
        if model not in self._digests:
            try:
                await asyncio.to_thread(self._refresh_model_digests)
            except RuntimeError:
                pass
        return TranslationOutput(
            texts=texts,
            timings=TranslationTimings(
                total_ms=(perf_counter() - started) * 1000,
                ollama_total_ms=self._nanoseconds_to_milliseconds(response.get("total_duration")),
                model_load_ms=self._nanoseconds_to_milliseconds(response.get("load_duration")),
                prompt_eval_ms=self._nanoseconds_to_milliseconds(response.get("prompt_eval_duration")),
                eval_ms=eval_ms,
                mode=translation_mode,
                model=model,
                model_digest=self._digests.get(model, model),
                prompt_tokens=prompt_tokens,
                output_tokens=output_tokens,
                tokens_per_second=tokens_per_second,
            ),
        )

    def _model_for(self, translation_mode: TranslationMode) -> str:
        if translation_mode == "fast":
            return self.fast_model
        if translation_mode == "quality":
            return self.quality_model
        raise ValueError(f"Unsupported translation mode: {translation_mode}")

    def _request(
        self,
        ordered_text: list[str],
        translation_mode: TranslationMode = "fast",
    ) -> dict:
        payload = (
            self._fast_payload(ordered_text)
            if translation_mode == "fast"
            else self._quality_payload(ordered_text)
        )
        return self._post_json("/api/chat", payload)

    def _fast_payload(self, ordered_text: list[str]) -> dict:
        source = [
            {
                "i": index,
                "s": text,
                "w": max(4, min(28, math.ceil(len("".join(text.split())) * 0.48))),
            }
            for index, text in enumerate(ordered_text)
        ]
        schema = {
            "type": "object",
            "properties": {
                "t": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "i": {"type": "integer"},
                            "t": {"type": "string"},
                        },
                        "required": ["i", "t"],
                    },
                }
            },
            "required": ["t"],
        }
        prompt = (
            f"Translate Japanese manga to {self.target_language}. Return each input i exactly once. "
            "Use the page for context, preserve names/tone, and keep every translation within its w-word budget. "
            "Return only JSON.\n"
            + json.dumps(source, ensure_ascii=False, separators=(",", ":"))
        )
        return {
            "model": self.fast_model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "keep_alive": self.keep_alive,
            "format": schema,
            "options": {
                "temperature": 0,
                "num_ctx": self.FAST_CONTEXT,
                "num_predict": self.FAST_NUM_PREDICT,
            },
        }

    def _quality_payload(self, ordered_text: list[str]) -> dict:
        marked = "\n".join(f"[{index}] {text}" for index, text in enumerate(ordered_text))
        # TranslateGemma requires a single user message with two blank lines
        # between the language instruction and the source text.
        target_code = (
            "en"
            if self.target_language.lower() == "english"
            else self.target_language.lower()
        )
        prompt = (
            f"You are a professional Japanese (ja) to {self.target_language} "
            f"({target_code}) translator. Your goal is to accurately convey the "
            "meaning and nuances of the original Japanese text while adhering to "
            f"{self.target_language} grammar, vocabulary, and cultural sensitivities.\n"
            f"Produce only the {self.target_language} translation, without any "
            "additional explanations or commentary. Please translate the following "
            f"Japanese text into {self.target_language}:\n\n\n{marked}"
        )
        return {
            "model": self.quality_model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {"temperature": 0, "num_ctx": self.FAST_CONTEXT},
        }

    def _prewarm_request(self) -> dict:
        # Use the identical chat format and inference options as a real Fast
        # request so Ollama retains the correct context allocation.
        response = self._post_json("/api/chat", self._fast_payload(["準備"]))
        try:
            self._refresh_model_digests()
        except RuntimeError:
            pass
        return response

    @staticmethod
    def _parse_fast(response: dict, region_count: int) -> list[str]:
        try:
            payload = json.loads(response["message"]["content"])
            if "t" in payload:
                pairs = [
                    (int(item["i"]), str(item["t"]).strip())
                    for item in payload["t"]
                ]
            else:
                pairs = [
                    (int(item["id"]), str(item["text"]).strip())
                    for item in payload["translations"]
                ]
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError("Fast translation returned malformed structured output.") from exc
        return OllamaTranslator._validated_texts(pairs, region_count)

    @classmethod
    def _parse_quality(cls, response: dict, region_count: int) -> list[str]:
        try:
            content = str(response["message"]["content"]).strip()
        except (KeyError, TypeError) as exc:
            raise RuntimeError("Quality translation returned no marked output.") from exc
        matches = list(cls._QUALITY_MARKER.finditer(content))
        if not matches or content[: matches[0].start()].strip():
            raise RuntimeError("Quality translation returned malformed region markers.")
        pairs = [(int(match.group(1)), match.group(2).strip()) for match in matches]
        return cls._validated_texts(pairs, region_count)

    @staticmethod
    def _validated_texts(pairs: list[tuple[int, str]], region_count: int) -> list[str]:
        by_id = {identifier: text for identifier, text in pairs}
        expected = set(range(region_count))
        if len(pairs) != region_count or set(by_id) != expected or any(not text for text in by_id.values()):
            raise RuntimeError(
                "Translation output must contain every region ID exactly once; no text was attached."
            )
        return [by_id[index] for index in range(region_count)]

    def _refresh_model_digests(self) -> None:
        payload = self._get_json("/api/tags")
        models = payload.get("models", [])
        if not isinstance(models, list):
            raise RuntimeError("Ollama returned an invalid model list.")
        for item in models:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("model") or "")
            digest = str(item.get("digest") or "")
            if name and digest:
                self._digests[name] = digest

    @staticmethod
    def _nonnegative_int(value) -> int | None:
        return int(value) if isinstance(value, (int, float)) and value >= 0 else None

    @staticmethod
    def _nanoseconds_to_milliseconds(value) -> float | None:
        if not isinstance(value, (int, float)) or value < 0:
            return None
        return value / 1_000_000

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
            raise RuntimeError(f"Ollama rejected the request ({exc.code}): {detail}") from exc
        except URLError as exc:
            raise RuntimeError(f"Could not reach Ollama at {self.base_url}: {exc.reason}") from exc
