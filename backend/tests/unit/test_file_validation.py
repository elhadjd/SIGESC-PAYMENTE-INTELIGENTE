"""File validation tests."""

import io

import pytest
from app.services.file_validation import FileValidationError, validate_upload
from PIL import Image

from tests.conftest import SAMPLE_RECEIPT_TEXT, make_synthetic_image, make_synthetic_pdf


def test_valid_pdf():
    content = make_synthetic_pdf(SAMPLE_RECEIPT_TEXT)
    result = validate_upload(content, "receipt.pdf")
    assert result.mime_type == "application/pdf"
    assert result.extension == ".pdf"
    assert result.page_count == 1
    assert len(result.sha256) == 64


def test_valid_png():
    content = make_synthetic_image(["Valor: 100,00 AOA"])
    result = validate_upload(content, "shot.png")
    assert result.mime_type == "image/png"
    assert result.page_count == 1


def test_reject_executable():
    content = b"MZ" + b"\x00" * 100
    with pytest.raises(FileValidationError) as exc:
        validate_upload(content, "malware.exe")
    assert exc.value.code in {"blocked_executable", "bad_extension", "unsupported_type"}


def test_reject_zip():
    content = b"PK\x03\x04" + b"\x00" * 50
    with pytest.raises(FileValidationError):
        validate_upload(content, "archive.zip")


def test_reject_extension_mismatch():
    content = make_synthetic_pdf("hello")
    with pytest.raises(FileValidationError) as exc:
        validate_upload(content, "fake.png")
    assert exc.value.code == "extension_mismatch"


def test_reject_empty():
    with pytest.raises(FileValidationError):
        validate_upload(b"", "empty.pdf")


def test_reject_oversized(monkeypatch):
    from app.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    monkeypatch.setattr(settings, "max_upload_bytes", 100)
    content = make_synthetic_pdf(SAMPLE_RECEIPT_TEXT)
    with pytest.raises(FileValidationError) as exc:
        validate_upload(content, "big.pdf", settings=settings)
    assert exc.value.code == "too_large"


def test_jpeg_validation():
    img = Image.new("RGB", (100, 100), color=(200, 200, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    result = validate_upload(buf.getvalue(), "photo.jpg")
    assert result.mime_type == "image/jpeg"
