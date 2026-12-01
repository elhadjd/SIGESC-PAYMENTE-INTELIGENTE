"""OCR engine factory — swap providers without touching callers."""

from __future__ import annotations

from app.config import get_settings
from app.engines.ocr.base import OCREngine
from app.engines.ocr.tesseract_engine import TesseractOCREngine


def get_ocr_engine(name: str | None = None) -> OCREngine:
    settings = get_settings()
    engine_name = (name or settings.ocr_engine).lower()
    if engine_name in {"tesseract", "default"}:
        return TesseractOCREngine()
    if engine_name == "paddle":
        # Optional: PaddleOCR can be wired here when the heavy dependency is installed.
        # Fall back to Tesseract so the platform remains operational.
        return TesseractOCREngine()
    raise ValueError(f"Unknown OCR engine: {engine_name}")
