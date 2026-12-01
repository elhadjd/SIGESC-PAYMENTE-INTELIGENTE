"""Strict file validation — never trust client-provided MIME or filename."""

from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path

import fitz  # PyMuPDF
from PIL import Image

from app.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# Magic byte signatures
_SIGNATURES: list[tuple[bytes, str, str]] = [
    (b"%PDF", "application/pdf", ".pdf"),
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"RIFF", "image/webp", ".webp"),  # WEBP also needs WEBP at offset 8
]

_BLOCKED_SIGNATURES = [
    b"PK\x03\x04",  # ZIP / Office / JAR
    b"Rar!\x1a\x07",
    b"\x1f\x8b",  # gzip
    b"MZ",  # PE executable
    b"\x7fELF",  # ELF
    b"#!",  # script
]


@dataclass
class ValidatedFile:
    content: bytes
    mime_type: str
    extension: str
    size_bytes: int
    page_count: int | None
    sha256: str


class FileValidationError(Exception):
    def __init__(self, message: str, code: str = "invalid_file") -> None:
        super().__init__(message)
        self.code = code


def _detect_type(content: bytes) -> tuple[str, str]:
    if len(content) < 12:
        raise FileValidationError("File too small to identify", "too_small")

    for blocked in _BLOCKED_SIGNATURES:
        if content.startswith(blocked):
            # WEBP starts with RIFF — handled separately; ZIP is blocked
            if blocked == b"PK\x03\x04":
                raise FileValidationError("Archives are not allowed", "blocked_archive")
            if blocked in (b"MZ", b"\x7fELF", b"#!"):
                raise FileValidationError("Executables are not allowed", "blocked_executable")
            if blocked.startswith(b"Rar") or blocked == b"\x1f\x8b":
                raise FileValidationError("Compressed archives are not allowed", "blocked_archive")

    # WEBP: RIFF....WEBP
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp", ".webp"

    for magic, mime, ext in _SIGNATURES:
        if content.startswith(magic):
            if mime == "image/webp":
                continue  # already handled
            return mime, ext

    raise FileValidationError("Unrecognized or unsupported file type", "unsupported_type")


def _count_pdf_pages(content: bytes, max_pages: int) -> int:
    try:
        doc = fitz.open(stream=content, filetype="pdf")
    except Exception as exc:
        raise FileValidationError(f"Corrupt or unreadable PDF: {exc}", "corrupt_pdf") from exc
    try:
        pages = doc.page_count
        if pages < 1:
            raise FileValidationError("PDF has no pages", "empty_pdf")
        if pages > max_pages:
            raise FileValidationError(
                f"PDF exceeds maximum of {max_pages} pages", "too_many_pages"
            )
        # Integrity: try reading first page
        _ = doc.load_page(0)
        return pages
    finally:
        doc.close()


def _validate_image(content: bytes, mime: str) -> int:
    try:
        img = Image.open(io.BytesIO(content))
        img.verify()
    except Exception as exc:
        raise FileValidationError(f"Corrupt or unreadable image: {exc}", "corrupt_image") from exc
    # reopen after verify
    img = Image.open(io.BytesIO(content))
    img.load()
    if img.width < 10 or img.height < 10:
        raise FileValidationError("Image dimensions too small", "image_too_small")
    return 1


def validate_upload(
    content: bytes,
    declared_filename: str,
    *,
    settings: Settings | None = None,
) -> ValidatedFile:
    """Validate uploaded bytes against extension allow-list, magic bytes, and integrity."""
    import hashlib

    settings = settings or get_settings()

    if not content:
        raise FileValidationError("Empty file", "empty")
    if len(content) > settings.max_upload_bytes:
        raise FileValidationError(
            f"File exceeds maximum size of {settings.max_upload_bytes} bytes",
            "too_large",
        )

    declared_ext = Path(declared_filename).suffix.lower()
    if declared_ext and declared_ext not in settings.allowed_extensions:
        raise FileValidationError(
            f"Extension '{declared_ext}' is not allowed",
            "bad_extension",
        )

    mime, detected_ext = _detect_type(content)
    if mime not in settings.allowed_mime_types:
        raise FileValidationError(f"MIME type '{mime}' is not allowed", "bad_mime")

    # Extension must agree with detected type (allow .jpeg for jpg)
    if declared_ext:
        normalized = ".jpg" if declared_ext == ".jpeg" else declared_ext
        expected = ".jpg" if detected_ext == ".jpg" else detected_ext
        jpeg_alias = normalized in {".jpg", ".jpeg"} and expected == ".jpg"
        if normalized != expected and not jpeg_alias:
            raise FileValidationError(
                "Declared extension does not match file content",
                "extension_mismatch",
            )

    page_count: int | None
    if mime == "application/pdf":
        page_count = _count_pdf_pages(content, settings.max_pdf_pages)
    else:
        page_count = _validate_image(content, mime)

    sha256 = hashlib.sha256(content).hexdigest()
    return ValidatedFile(
        content=content,
        mime_type=mime,
        extension=detected_ext if detected_ext != ".jpg" else (
            declared_ext if declared_ext in {".jpg", ".jpeg"} else ".jpg"
        ),
        size_bytes=len(content),
        page_count=page_count,
        sha256=sha256,
    )
