"""Stream multipart uploads to staging with a hard size cap (Sprint A2.1)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile
from starlette.requests import ClientDisconnect

from app.config import Settings, get_settings
from app.core.logging import get_logger
from app.services.file_validation import FileValidationError
from app.services.storage import DEFAULT_CHUNK_SIZE, StagingFile, StorageService

logger = get_logger(__name__)


@dataclass
class StreamedUpload:
    """Result of streaming an upload into a staging file."""

    staging: StagingFile
    size_bytes: int
    sha256: str
    filename: str

    @property
    def path(self) -> Path:
        return self.staging.path

    def cleanup(self) -> None:
        self.staging.cleanup()


# Multipart bodies include boundaries + form fields; allow a small overhead
# on the HTTP Content-Length early check. File bytes are still hard-capped
# at max_upload_bytes during the chunked read.
_MULTIPART_OVERHEAD_ALLOWANCE = 1024 * 1024  # 1 MiB


def reject_if_content_length_exceeds(
    content_length: str | None, max_bytes: int
) -> None:
    """Early reject when Content-Length is present and clearly exceeds the limit."""
    if content_length is None or content_length == "":
        return
    try:
        length = int(content_length)
    except ValueError as exc:
        raise FileValidationError("Invalid Content-Length", "bad_content_length") from exc
    if length < 0:
        raise FileValidationError("Invalid Content-Length", "bad_content_length")
    if length > max_bytes + _MULTIPART_OVERHEAD_ALLOWANCE:
        raise FileValidationError(
            f"File exceeds maximum size of {max_bytes} bytes",
            "too_large",
        )


async def stream_upload_to_staging(
    upload: UploadFile,
    storage: StorageService,
    *,
    max_bytes: int | None = None,
    content_length: str | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    settings: Settings | None = None,
) -> StreamedUpload:
    """
    Stream ``upload`` into a unique staging file.

    Enforces ``max_upload_bytes`` during the read (not only after).
    Does not trust Content-Length alone, but rejects early when it is present
    and too large. Cleans up staging on any failure or client disconnect.
    """
    settings = settings or get_settings()
    limit = max_bytes if max_bytes is not None else settings.max_upload_bytes
    reject_if_content_length_exceeds(content_length, limit)

    staging = storage.create_staging()
    digest = hashlib.sha256()
    total = 0
    filename = upload.filename or "upload.bin"

    try:
        while True:
            try:
                chunk = await upload.read(chunk_size)
            except ClientDisconnect:
                staging.cleanup()
                raise
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                staging.cleanup()
                raise FileValidationError(
                    f"File exceeds maximum size of {limit} bytes",
                    "too_large",
                )
            digest.update(chunk)
            await storage.write_staging_chunk(staging, chunk)

        if total == 0:
            staging.cleanup()
            raise FileValidationError("Empty file", "empty")

        return StreamedUpload(
            staging=staging,
            size_bytes=total,
            sha256=digest.hexdigest(),
            filename=filename,
        )
    except FileValidationError:
        raise
    except ClientDisconnect:
        raise
    except Exception:
        staging.cleanup()
        logger.warning("upload_stream_failed error_type=unexpected")
        raise
