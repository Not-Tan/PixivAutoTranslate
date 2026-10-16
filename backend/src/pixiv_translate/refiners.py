from __future__ import annotations

import asyncio
import math
import os
import re
import threading
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from time import perf_counter
from typing import Protocol

from PIL import Image

from .glossary import TranslationGlossary
from .ocr import RecognizedRegion, is_recovery_candidate


@dataclass(frozen=True)
class RefinementTimings:
    model_load_ms: float = 0.0
    inference_ms: float = 0.0
    total_ms: float = 0.0
    selected_blocks: int = 0
    refined_blocks: int = 0
    fallback_blocks: int = 0
    error: str | None = None


@dataclass(frozen=True)
class BlockRefinement:
    regions: list[RecognizedRegion]
    timings: RefinementTimings


class BlockRefiner(Protocol):
    async def prewarm(self) -> None: ...

    async def refine(
        self,
        image: Image.Image,
        regions: list[RecognizedRegion],
    ) -> BlockRefinement: ...


class MangaOcrRefiner:
    """Re-recognize selected full text blocks with the manga-specific model."""

    _JAPANESE_TEXT = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uff66-\uff9f]")
    _MIN_HIGH_CONFIDENCE_AGREEMENT = 0.96
    _MIN_LOW_CONFIDENCE_AGREEMENT = 0.55
    _MIN_UNCORROBORATED_CONFIDENCE = 0.50
    _MIN_REPLACEMENT_AREA = 0.0005
    _MIN_JAPANESE_CHARACTERS = 2
    _MIN_JAPANESE_DENSITY = 0.35
    _SELECTION_CONFIDENCE = 0.55
    _SELECTION_JAPANESE_DENSITY = 0.75
    _LATIN_OR_DIGIT = re.compile(r"[A-Za-z0-9]")

    def __init__(
        self,
        model_name: str = "kha-white/manga-ocr-base",
        confidence_threshold: float = 0.78,
        padding_ratio: float = 0.01,
        force_cpu: bool = False,
        model_cache_dir: str | None = None,
        max_blocks_per_page: int = 4,
        glossary: TranslationGlossary | None = None,
    ) -> None:
        if not 0 <= confidence_threshold <= 1:
            raise ValueError("confidence_threshold must be between 0 and 1.")
        if not 0 <= padding_ratio <= 0.1:
            raise ValueError("padding_ratio must be between 0 and 0.1.")
        self.model_name = model_name
        self.confidence_threshold = confidence_threshold
        self.padding_ratio = padding_ratio
        self.force_cpu = force_cpu
        self.model_cache_dir = model_cache_dir
        if max_blocks_per_page < 1:
            raise ValueError("max_blocks_per_page must be positive.")
        self.max_blocks_per_page = max_blocks_per_page
        self.glossary = glossary or TranslationGlossary()
        if self.model_cache_dir:
            # Configure Hugging Face before PaddleOCR or another dependency can
            # import huggingface_hub and freeze its cache constants.
            cache_home = os.path.abspath(
                os.path.join(self.model_cache_dir, "huggingface")
            )
            os.environ.setdefault("HF_HOME", cache_home)
            os.environ.setdefault(
                "HUGGINGFACE_HUB_CACHE",
                os.path.join(cache_home, "hub"),
            )
        self._model = None
        self._model_lock = threading.Lock()
        self._inference_lock = threading.Lock()
        self._load_error: str | None = None

    async def prewarm(self) -> None:
        await asyncio.to_thread(self._prewarm_sync)

    async def refine(
        self,
        image: Image.Image,
        regions: list[RecognizedRegion],
    ) -> BlockRefinement:
        return await asyncio.to_thread(
            self._refine_sync,
            image.copy(),
            list(regions),
        )

    def should_refine(self, region: RecognizedRegion) -> bool:
        return bool(self.verification_reasons(region))

    def verification_reasons(self, region: RecognizedRegion) -> tuple[str, ...]:
        if region.recognition_missing:
            return ("detected_without_text",) if is_recovery_candidate(region) else ()
        compact = "".join(
            character
            for character in region.source_text
            if not character.isspace()
        )
        if len(compact) < 2 and region.detection_kind != "outlined":
            return ()
        japanese_density, latin_or_digit_count, meaningful_count = self._selection_evidence(region)
        japanese_count = len(self._JAPANESE_TEXT.findall(region.source_text))
        reasons: list[str] = []
        if region.confidence < self._SELECTION_CONFIDENCE:
            reasons.append("low_confidence")
        if japanese_density < self._SELECTION_JAPANESE_DENSITY:
            reasons.append("low_japanese_density")
        # Even one ASCII character embedded in an otherwise Japanese block is
        # useful verification evidence. The old 15% threshold missed isolated
        # errors such as Dの小屋, trailing "a", and 魔獣D.
        if latin_or_digit_count and japanese_count:
            reasons.append("embedded_latin_or_digit")
        if self.glossary.near_source_matches(region.source_text):
            reasons.append("glossary_near_match")
        if meaningful_count == 0 and region.detection_kind == "outlined":
            reasons.append("outlined_without_text")
        return tuple(dict.fromkeys(reasons))

    def _selection_evidence(self, region: RecognizedRegion) -> tuple[float, int, int]:
        compact = "".join(character for character in region.source_text if not character.isspace())
        meaningful = [
            character
            for character in compact
            if character.isalnum() or self._JAPANESE_TEXT.match(character)
        ]
        japanese_count = len(self._JAPANESE_TEXT.findall(region.source_text))
        japanese_density = japanese_count / max(1, len(meaningful))
        latin_or_digit_count = len(self._LATIN_OR_DIGIT.findall(region.source_text))
        return japanese_density, latin_or_digit_count, len(meaningful)

    def _prewarm_sync(self) -> None:
        with self._inference_lock:
            self._get_model()

    def _refine_sync(
        self,
        image: Image.Image,
        regions: list[RecognizedRegion],
    ) -> BlockRefinement:
        total_started = perf_counter()
        candidates = [
            index
            for index, region in enumerate(regions)
            if self.should_refine(region)
            and region.bbox.width * region.bbox.height
            >= self._MIN_REPLACEMENT_AREA
        ]
        selected = sorted(
            candidates,
            key=lambda index: self._selection_priority(regions[index]),
        )[: self.max_blocks_per_page]
        if not selected:
            return BlockRefinement(
                regions=regions,
                timings=RefinementTimings(
                    total_ms=(perf_counter() - total_started) * 1000
                ),
            )

        with self._inference_lock:
            model_load_started = perf_counter()
            model_was_loaded = self._model is not None
            try:
                model = self._get_model()
            except Exception as exc:
                return BlockRefinement(
                    regions=regions,
                    timings=RefinementTimings(
                        model_load_ms=(perf_counter() - model_load_started) * 1000,
                        total_ms=(perf_counter() - total_started) * 1000,
                        selected_blocks=len(selected),
                        fallback_blocks=len(selected),
                        error=str(exc),
                    ),
                )
            model_load_ms = (
                0.0
                if model_was_loaded
                else (perf_counter() - model_load_started) * 1000
            )

            output = list(regions)
            inference_ms = 0.0
            refined_blocks = 0
            fallback_blocks = 0
            errors: list[str] = []
            for index in selected:
                region = regions[index]
                crop = self._crop_block(image, region)
                inference_started = perf_counter()
                try:
                    refined_text = str(model(crop)).strip()
                except Exception as exc:
                    errors.append(str(exc))
                    fallback_blocks += 1
                    inference_ms += (perf_counter() - inference_started) * 1000
                    continue
                inference_ms += (perf_counter() - inference_started) * 1000
                if not self._should_accept_replacement(region, refined_text, image.size):
                    fallback_blocks += 1
                    continue

                output[index] = replace(
                    region,
                    source_text=refined_text,
                    source_segments=(
                        region.source_segments or (region.source_text,)
                    ),
                    recognition_provider="mangaocr",
                    recognition_missing=False,
                )
                refined_blocks += 1

        return BlockRefinement(
            regions=output,
            timings=RefinementTimings(
                model_load_ms=model_load_ms,
                inference_ms=inference_ms,
                total_ms=(perf_counter() - total_started) * 1000,
                selected_blocks=len(selected),
                refined_blocks=refined_blocks,
                fallback_blocks=fallback_blocks,
                error="; ".join(dict.fromkeys(errors)) or None,
            ),
        )

    def _selection_priority(self, region: RecognizedRegion) -> tuple[float, ...]:
        japanese_density, latin_or_digit_count, meaningful_count = (
            self._selection_evidence(region)
        )
        near_glossary = bool(self.glossary.near_source_matches(region.source_text))
        area = region.bbox.width * region.bbox.height
        # A high-evidence detector placeholder means Paddle found the styled
        # glyph group but returned no usable text. Recover that missing
        # dialogue before spending the single Manga OCR crop on a small noisy
        # digit or a partially readable block.
        return (
            0.0 if region.recognition_missing else 1.0,
            0.0 if meaningful_count == 0 else 1.0,
            0.0 if near_glossary else 1.0,
            0.0 if latin_or_digit_count else 1.0,
            japanese_density,
            region.confidence,
            -area,
        )

    def _get_model(self):
        if self._model is not None:
            return self._model
        if self._load_error is not None:
            raise RuntimeError(self._load_error)
        with self._model_lock:
            if self._model is not None:
                return self._model
            if self._load_error is not None:
                raise RuntimeError(self._load_error)
            try:
                from manga_ocr import MangaOcr

                self._model = MangaOcr(
                    pretrained_model_name_or_path=self.model_name,
                    force_cpu=self.force_cpu,
                )
            except Exception as exc:
                self._load_error = (
                    "Manga OCR is unavailable. Install the backend with the "
                    f"manga-ocr extra. Original error: {exc}"
                )
                raise RuntimeError(self._load_error) from exc
            return self._model

    def _crop_block(
        self,
        image: Image.Image,
        region: RecognizedRegion,
    ) -> Image.Image:
        bbox = region.bbox
        padding_x = max(self.padding_ratio, bbox.width * 0.08)
        padding_y = max(self.padding_ratio, bbox.height * 0.03)
        left = max(0.0, bbox.x - padding_x)
        top = max(0.0, bbox.y - padding_y)
        right = min(1.0, bbox.x + bbox.width + padding_x)
        bottom = min(1.0, bbox.y + bbox.height + padding_y)
        width, height = image.size
        return image.crop(
            (
                math.floor(left * width),
                math.floor(top * height),
                math.ceil(right * width),
                math.ceil(bottom * height),
            )
        )

    @classmethod
    def _contains_japanese(cls, text: str) -> bool:
        return bool(cls._JAPANESE_TEXT.search(text))

    def _should_accept_replacement(
        self,
        region: RecognizedRegion,
        refined_text: str,
        image_size: tuple[int, int] | None = None,
    ) -> bool:
        manga_japanese = "".join(self._JAPANESE_TEXT.findall(refined_text))
        compact_manga = "".join(refined_text.split())
        if (
            len(manga_japanese) < (1 if region.recognition_missing else self._MIN_JAPANESE_CHARACTERS)
            or len(manga_japanese) / max(1, len(compact_manga))
            < self._MIN_JAPANESE_DENSITY
            or region.bbox.width * region.bbox.height
            < self._MIN_REPLACEMENT_AREA
        ):
            return False

        paddle_japanese = "".join(
            self._JAPANESE_TEXT.findall(region.source_text)
        )
        if region.recognition_missing:
            if not is_recovery_candidate(region) or image_size is None:
                return False
            # No textual agreement is possible for a blank reading. Require
            # strong detection, Japanese output and a geometry-bounded length.
            # When a blank column joined a readable one, preserve that known
            # text; do not reject a genuine recovery solely for being longer.
            boxes = region.source_segment_bboxes or (region.bbox,)
            slots = sum(
                max(box.width * image_size[0], box.height * image_size[1])
                / max(1, min(box.width * image_size[0], box.height * image_size[1]))
                for box in boxes
            )
            if len(manga_japanese) > max(8, math.ceil(slots * 4)):
                return False
            if len(manga_japanese) / max(1, len(compact_manga)) < 0.75:
                return False
            if paddle_japanese:
                matched = sum(block.size for block in SequenceMatcher(
                    None, paddle_japanese, manga_japanese, autojunk=False
                ).get_matching_blocks())
                return matched / len(paddle_japanese) >= 0.90
            return True
        if not paddle_japanese:
            # Manga OCR can turn texture, rain, or outlined sound effects into
            # plausible Japanese. Require a credible detector/recognizer score
            # before it can replace a non-Japanese Paddle reading.
            return region.confidence >= self._MIN_UNCORROBORATED_CONFIDENCE

        length_ratio = len(manga_japanese) / max(1, len(paddle_japanese))
        if not 0.65 <= length_ratio <= 1.50:
            return False

        agreement = SequenceMatcher(
            None,
            paddle_japanese,
            manga_japanese,
        ).ratio()
        if region.confidence < self.confidence_threshold:
            return agreement >= self._MIN_LOW_CONFIDENCE_AGREEMENT

        if self.glossary.corroborates_replacement(
            region.source_text, refined_text
        ):
            return agreement >= self._MIN_LOW_CONFIDENCE_AGREEMENT

        paddle_ascii = len(self._LATIN_OR_DIGIT.findall(region.source_text))
        manga_ascii = len(self._LATIN_OR_DIGIT.findall(refined_text))
        if paddle_ascii and manga_ascii < paddle_ascii:
            return agreement >= 0.72

        # A specialist result should not displace a strong Japanese Paddle
        # reading when the two models substantially disagree. Identical output
        # is also left untouched so diagnostics retain the original provider.
        return self._MIN_HIGH_CONFIDENCE_AGREEMENT <= agreement < 1.0
