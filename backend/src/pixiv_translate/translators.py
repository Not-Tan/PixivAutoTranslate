from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from time import perf_counter
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from pydantic import BaseModel


@dataclass(frozen=True)
class TranslationTimings:
    total_ms: float = 0.0
    ollama_total_ms: float | None = None
    model_load_ms: float | None = None
    prompt_eval_ms: float | None = None
    eval_ms: float | None = None


@dataclass(frozen=True)
class TranslationOutput:
    texts: list[str]
    timings: TranslationTimings


class Translator(Protocol):
    async def translate(self, ordered_text: list[str]) -> TranslationOutput: ...

    async def prewarm(self) -> None: ...


class MockTranslator:
    async def prewarm(self) -> None:
        return None

    async def translate(self, ordered_text: list[str]) -> TranslationOutput:
        return TranslationOutput(
            texts=[
                "Demo translation - configure Ollama for real output"
                for _ in ordered_text
            ],
            timings=TranslationTimings(),
        )


class TranslationItem(BaseModel):
    id: int
    text: str


class TranslationBatch(BaseModel):
    translations: list[TranslationItem]


class OllamaTranslator:
    """Contextual JSON translation through Ollama's loopback chat API."""

    def __init__(
        self,
        model: str,
        target_language: str = "English",
        base_url: str = "http://127.0.0.1:11434",
        timeout_seconds: float = 120,
        keep_alive: str = "30m",
    ) -> None:
        parsed = urlparse(base_url)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Ollama URL must be an HTTP loopback address.")
        if not model.strip():
            raise ValueError("An Ollama model name is required.")
        if not keep_alive.strip():
            raise ValueError("Ollama keep_alive cannot be empty.")
        self.model = model.strip()
        self.target_language = target_language
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.keep_alive = keep_alive.strip()

    async def prewarm(self) -> None:
        await asyncio.to_thread(self._prewarm_request)

    async def translate(self, ordered_text: list[str]) -> TranslationOutput:
        if not ordered_text:
            return TranslationOutput(texts=[], timings=TranslationTimings())
        started = perf_counter()
        response = await asyncio.to_thread(self._request, ordered_text)
        try:
            content = response["message"]["content"]
            batch = TranslationBatch.model_validate_json(content)
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("Ollama returned an invalid translation payload.") from exc

        by_id = {item.id: item.text.strip() for item in batch.translations}
        expected = set(range(len(ordered_text)))
        if (
            len(batch.translations) != len(ordered_text)
            or set(by_id) != expected
            or any(not text for text in by_id.values())
        ):
            raise RuntimeError("Ollama did not return exactly one translation for every region.")
        return TranslationOutput(
            texts=[by_id[index] for index in range(len(ordered_text))],
            timings=TranslationTimings(
                total_ms=(perf_counter() - started) * 1000,
                ollama_total_ms=self._nanoseconds_to_milliseconds(
                    response.get("total_duration")
                ),
                model_load_ms=self._nanoseconds_to_milliseconds(
                    response.get("load_duration")
                ),
                prompt_eval_ms=self._nanoseconds_to_milliseconds(
                    response.get("prompt_eval_duration")
                ),
                eval_ms=self._nanoseconds_to_milliseconds(
                    response.get("eval_duration")
                ),
            ),
        )

    @staticmethod
    def _nanoseconds_to_milliseconds(value) -> float | None:
        if not isinstance(value, (int, float)) or value < 0:
            return None
        return value / 1_000_000

    def _request(self, ordered_text: list[str]) -> dict:
        source = [{"id": index, "text": text} for index, text in enumerate(ordered_text)]
        schema = TranslationBatch.model_json_schema()
        prompt = (
            f"Translate every Japanese manga text region into {self.target_language}. "
            "Use the full ordered list as conversational context. Preserve tone, names, and sound "
            "effects; prefer natural localization over literal wording. Keep each id unchanged.\n\n"
            f"Input JSON:\n{json.dumps(source, ensure_ascii=False)}"
        )
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "system",
                    "content": "You are a professional Japanese manga localizer. Return only the requested schema.",
                },
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "keep_alive": self.keep_alive,
            "format": schema,
            "options": {"temperature": 0},
        }

        return self._post_json("/api/chat", payload)

    def _prewarm_request(self) -> dict:
        return self._post_json(
            "/api/generate",
            {
                "model": self.model,
                "prompt": "",
                "stream": False,
                "keep_alive": self.keep_alive,
            },
        )

    def _post_json(self, path: str, payload: dict) -> dict:
        request = Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Ollama rejected the translation request ({exc.code}): {detail}") from exc
        except URLError as exc:
            raise RuntimeError(f"Could not reach Ollama at {self.base_url}: {exc.reason}") from exc
