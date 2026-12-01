"""Tesseract OCR implementation (default, technically viable baseline)."""

from __future__ import annotations

import numpy as np
import pytesseract
from PIL import Image

from app.config import get_settings
from app.engines.ocr.base import OCREngine, OCRResult


class TesseractOCREngine(OCREngine):
    name = "tesseract"

    def __init__(self) -> None:
        settings = get_settings()
        if settings.tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd
        self.languages = settings.ocr_languages

    def extract_text(self, image: np.ndarray) -> OCRResult:
        # OpenCV BGR → RGB when the array has color channels
        pil = (
            Image.fromarray(image)
            if image.ndim == 2
            else Image.fromarray(image[:, :, ::-1])
        )

        data = pytesseract.image_to_data(pil, lang=self.languages, output_type=pytesseract.Output.DICT)
        text = pytesseract.image_to_string(pil, lang=self.languages)

        confidences = [float(c) for c in data.get("conf", []) if str(c) not in {"-1", ""}]
        avg_conf = (sum(confidences) / len(confidences) / 100.0) if confidences else 0.0

        blocks: list[dict] = []
        n = len(data.get("text", []))
        for i in range(n):
            word = (data["text"][i] or "").strip()
            if not word:
                continue
            try:
                conf = float(data["conf"][i])
            except (ValueError, TypeError):
                conf = -1
            if conf < 0:
                continue
            blocks.append(
                {
                    "text": word,
                    "confidence": conf / 100.0,
                    "left": data["left"][i],
                    "top": data["top"][i],
                    "width": data["width"][i],
                    "height": data["height"][i],
                }
            )

        return OCRResult(
            text=text.strip(),
            confidence=round(avg_conf, 4),
            blocks=blocks,
            engine=self.name,
        )
