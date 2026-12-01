"""OCR engine tests — uses synthetic images; skips if tesseract binary missing."""

import shutil

import numpy as np
import pytest
from app.engines.ocr.tesseract_engine import TesseractOCREngine

from tests.conftest import make_synthetic_image

pytestmark = pytest.mark.skipif(
    shutil.which("tesseract") is None,
    reason="tesseract binary not installed",
)


def test_tesseract_extracts_text():
    content = make_synthetic_image(["REF-OCR-42", "Valor: 99,00"])
    import cv2

    arr = np.frombuffer(content, dtype=np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    engine = TesseractOCREngine()
    result = engine.extract_text(image)
    assert result.engine == "tesseract"
    assert isinstance(result.text, str)
    assert 0.0 <= result.confidence <= 1.0
