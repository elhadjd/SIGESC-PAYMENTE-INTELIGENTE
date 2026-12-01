"""Document extraction pipeline — PDF text / OCR + field interpretation."""

from __future__ import annotations

from dataclasses import dataclass, field

import fitz

from app.core.logging import get_logger
from app.engines.extraction.fields import ExtractedFieldData
from app.engines.extraction.image_prep import (
    correct_orientation,
    load_image_bytes,
    pdf_page_to_image,
    prepare_for_ocr,
)
from app.engines.extraction.parsers import ParseContext, parse_fields
from app.engines.ocr import OCREngine, get_ocr_engine

logger = get_logger(__name__)

# Minimum characters of embedded PDF text considered "usable"
_MIN_USABLE_TEXT = 40


@dataclass
class ExtractionResult:
    fields: list[ExtractedFieldData] = field(default_factory=list)
    raw_text: str = ""
    quality_score: float = 0.0
    page_count: int = 0
    used_ocr: bool = False
    engine: str = ""


class ExtractionPipeline:
    def __init__(self, ocr: OCREngine | None = None) -> None:
        self.ocr = ocr or get_ocr_engine()

    def extract(self, content: bytes, mime_type: str) -> ExtractionResult:
        if mime_type == "application/pdf":
            return self._extract_pdf(content)
        return self._extract_image(content)

    def _extract_pdf(self, content: bytes) -> ExtractionResult:
        doc = fitz.open(stream=content, filetype="pdf")
        texts: list[str] = []
        fields: list[ExtractedFieldData] = []
        used_ocr = False
        confidences: list[float] = []

        try:
            for page_index in range(doc.page_count):
                page = doc.load_page(page_index)
                embedded = (page.get_text("text") or "").strip()
                page_num = page_index + 1

                if len(embedded) >= _MIN_USABLE_TEXT:
                    texts.append(embedded)
                    page_fields = parse_fields(
                        ParseContext(
                            text=embedded,
                            page_number=page_num,
                            confidence=0.95,
                            source="pdf_text",
                        )
                    )
                    fields.extend(page_fields)
                    confidences.append(0.95)
                else:
                    used_ocr = True
                    image = pdf_page_to_image(page)
                    prepared = prepare_for_ocr(image)
                    ocr_result = self.ocr.extract_text(prepared)
                    texts.append(ocr_result.text)
                    confidences.append(ocr_result.confidence)
                    page_fields = parse_fields(
                        ParseContext(
                            text=ocr_result.text,
                            page_number=page_num,
                            confidence=ocr_result.confidence,
                            source="ocr",
                        )
                    )
                    fields.extend(page_fields)
        finally:
            doc.close()

        raw = "\n\n".join(texts)
        # Deduplicate fields by name keeping highest confidence
        fields = _dedupe_fields(fields)
        quality = _quality_score(raw, confidences, fields)
        return ExtractionResult(
            fields=fields,
            raw_text=raw,
            quality_score=quality,
            page_count=len(texts),
            used_ocr=used_ocr,
            engine=self.ocr.name if used_ocr else "pdf_text",
        )

    def _extract_image(self, content: bytes) -> ExtractionResult:
        oriented = correct_orientation(content)
        image = load_image_bytes(oriented)
        prepared = prepare_for_ocr(image)
        ocr_result = self.ocr.extract_text(prepared)
        fields = parse_fields(
            ParseContext(
                text=ocr_result.text,
                page_number=1,
                confidence=ocr_result.confidence,
                source="ocr",
            )
        )
        quality = _quality_score(ocr_result.text, [ocr_result.confidence], fields)
        return ExtractionResult(
            fields=fields,
            raw_text=ocr_result.text,
            quality_score=quality,
            page_count=1,
            used_ocr=True,
            engine=self.ocr.name,
        )


def _dedupe_fields(fields: list[ExtractedFieldData]) -> list[ExtractedFieldData]:
    best: dict[str, ExtractedFieldData] = {}
    for f in fields:
        existing = best.get(f.field_name)
        if existing is None:
            best[f.field_name] = f
            continue
        ec = existing.confidence or 0.0
        nc = f.confidence or 0.0
        if nc > ec:
            best[f.field_name] = f
    return list(best.values())


def _quality_score(
    raw_text: str, confidences: list[float], fields: list[ExtractedFieldData]
) -> float:
    if not raw_text.strip():
        return 0.0
    text_factor = min(len(raw_text.strip()) / 400.0, 1.0)
    conf_factor = sum(confidences) / len(confidences) if confidences else 0.0
    field_factor = min(len(fields) / 8.0, 1.0)
    score = 0.4 * conf_factor + 0.3 * text_factor + 0.3 * field_factor
    return round(min(max(score, 0.0), 1.0), 4)
