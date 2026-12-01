"""Strict file validation — never trust client-provided MIME or filename."""

from __future__ import annotations

import hashlib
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

_HEADER_READ = 16


@dataclass
class ValidatedFile:
    mime_type: str
    extension: str
    size_bytes: int
    page_count: int | None
    sha256: str
    # Optional: only present when validating from in-memory bytes (unit tests)
    content: bytes | None = None
    path: Path | None = None


class FileValidationError(Exception):
    def __init__(self, message: str, code: str = "invalid_file") -> None:
        super().__init__(message)
        self.code = code


def _detect_type(header: bytes) -> tuple[str, str]:
    if len(header) < 12:
        raise FileValidationError("File too small to identify", "too_small")

    for blocked in _BLOCKED_SIGNATURES:
        if header.startswith(blocked):
            if blocked == b"PK\x03\x04":
                raise FileValidationError("Archives are not allowed", "blocked_archive")
            if blocked in (b"MZ", b"\x7fELF", b"#!"):
                raise FileValidationError("Executables are not allowed", "blocked_executable")
            if blocked.startswith(b"Rar") or blocked == b"\x1f\x8b":
                raise FileValidationError("Compressed archives are not allowed", "blocked_archive")

    if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp", ".webp"

    for magic, mime, ext in _SIGNATURES:
        if header.startswith(magic):
            if mime == "image/webp":
                continue
            return mime, ext

    raise FileValidationError("Unrecognized or unsupported file type", "unsupported_type")


def _count_pdf_pages_path(path: Path, max_pages: int) -> int:
    try:
        doc = fitz.open(path)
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
        _ = doc.load_page(0)
        return pages
    finally:
        doc.close()


def _count_pdf_pages_bytes(content: bytes, max_pages: int) -> int:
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
        _ = doc.load_page(0)
        return pages
    finally:
        doc.close()


def _validate_image_path(path: Path) -> int:
    try:
        with Image.open(path) as img:
            img.verify()
        with Image.open(path) as img:
            img.load()
            if img.width < 10 or img.height < 10:
                raise FileValidationError("Image dimensions too small", "image_too_small")
    except FileValidationError:
        raise
    except Exception as exc:
        raise FileValidationError(f"Corrupt or unreadable image: {exc}", "corrupt_image") from exc
    return 1


def _validate_image_bytes(content: bytes) -> int:
    import io

    try:
        img = Image.open(io.BytesIO(content))
        img.verify()
    except Exception as exc:
        raise FileValidationError(f"Corrupt or unreadable image: {exc}", "corrupt_image") from exc
    img = Image.open(io.BytesIO(content))
    img.load()
    if img.width < 10 or img.height < 10:
        raise FileValidationError("Image dimensions too small", "image_too_small")
    return 1


def _resolve_extension(declared_ext: str, detected_ext: str) -> str:
    if detected_ext != ".jpg":
        return detected_ext
    if declared_ext in {".jpg", ".jpeg"}:
        return declared_ext
    return ".jpg"


def _check_extension_agreement(declared_ext: str, detected_ext: str) -> None:
    if not declared_ext:
        return
    normalized = ".jpg" if declared_ext == ".jpeg" else declared_ext
    expected = ".jpg" if detected_ext == ".jpg" else detected_ext
    jpeg_alias = normalized in {".jpg", ".jpeg"} and expected == ".jpg"
    if normalized != expected and not jpeg_alias:
        raise FileValidationError(
            "Declared extension does not match file content",
            "extension_mismatch",
        )


def validate_upload_path(
    path: Path,
    declared_filename: str,
    *,
    size_bytes: int,
    sha256: str,
    settings: Settings | None = None,
) -> ValidatedFile:
    """
    Validate a file already on disk (staging) without loading it fully into RAM.

    Magic bytes are read from a small header; PDF/image integrity uses path-based APIs.
    """
    settings = settings or get_settings()

    if size_bytes <= 0:
        raise FileValidationError("Empty file", "empty")
    if size_bytes > settings.max_upload_bytes:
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

    with path.open("rb") as fh:
        header = fh.read(_HEADER_READ)

    mime, detected_ext = _detect_type(header)
    if mime not in settings.allowed_mime_types:
        raise FileValidationError(f"MIME type '{mime}' is not allowed", "bad_mime")

    _check_extension_agreement(declared_ext, detected_ext)

    if mime == "application/pdf":
        page_count = _count_pdf_pages_path(path, settings.max_pdf_pages)
    else:
        page_count = _validate_image_path(path)

    return ValidatedFile(
        mime_type=mime,
        extension=_resolve_extension(declared_ext, detected_ext),
        size_bytes=size_bytes,
        page_count=page_count,
        sha256=sha256.lower(),
        path=path,
    )


def validate_upload(
    content: bytes,
    declared_filename: str,
    *,
    settings: Settings | None = None,
) -> ValidatedFile:
    """Validate uploaded bytes (unit-test / compatibility helper)."""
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

    mime, detected_ext = _detect_type(content[:_HEADER_READ] if len(content) >= _HEADER_READ else content)
    if mime not in settings.allowed_mime_types:
        raise FileValidationError(f"MIME type '{mime}' is not allowed", "bad_mime")

    _check_extension_agreement(declared_ext, detected_ext)

    if mime == "application/pdf":
        page_count = _count_pdf_pages_bytes(content, settings.max_pdf_pages)
    else:
        page_count = _validate_image_bytes(content)

    sha256 = hashlib.sha256(content).hexdigest()
    return ValidatedFile(
        content=content,
        mime_type=mime,
        extension=_resolve_extension(declared_ext, detected_ext),
        size_bytes=len(content),
        page_count=page_count,
        sha256=sha256,
    )
