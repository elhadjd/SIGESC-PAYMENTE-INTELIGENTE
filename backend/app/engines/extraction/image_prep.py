"""Image preprocessing for OCR: orientation, contrast, deskew helpers."""

from __future__ import annotations

import io

import cv2
import numpy as np
from PIL import Image, ImageOps


def load_image_bytes(content: bytes) -> np.ndarray:
    """Load image bytes into an OpenCV BGR array."""
    arr = np.frombuffer(content, dtype=np.uint8)
    image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if image is None:
        # Fallback via Pillow
        pil = Image.open(io.BytesIO(content)).convert("RGB")
        image = cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)
    return image


def correct_orientation(content: bytes) -> bytes:
    """Apply EXIF orientation when present; return possibly rewritten bytes."""
    try:
        pil = Image.open(io.BytesIO(content))
        pil = ImageOps.exif_transpose(pil)
        buf = io.BytesIO()
        fmt = pil.format or "PNG"
        if fmt.upper() == "JPEG":
            pil = pil.convert("RGB")
        pil.save(buf, format=fmt)
        return buf.getvalue()
    except Exception:
        return content


def prepare_for_ocr(image: np.ndarray) -> np.ndarray:
    """Grayscale + adaptive contrast boost for OCR."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image.copy()
    # Mild denoise
    gray = cv2.fastNlMeansDenoising(gray, h=10)
    # Contrast via CLAHE
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(gray)
    # Adaptive threshold for receipt-like docs can help; keep a soft version too
    return enhanced


def pdf_page_to_image(page, dpi: int = 200) -> np.ndarray:
    """Render a PyMuPDF page to a BGR OpenCV image."""
    zoom = dpi / 72.0
    mat = page.get_pixmap(matrix=__import__("fitz").Matrix(zoom, zoom), alpha=False)
    img = np.frombuffer(mat.samples, dtype=np.uint8).reshape(mat.height, mat.width, 3)
    # Pixmap is RGB
    return cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
