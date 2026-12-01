"""Modular OCR providers."""

from app.engines.ocr.base import OCREngine, OCRResult
from app.engines.ocr.factory import get_ocr_engine

__all__ = ["OCREngine", "OCRResult", "get_ocr_engine"]
