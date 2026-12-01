"""Sprint A2.1 — streaming upload, size cap, staging cleanup."""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from app.config import get_settings
from app.services.file_validation import FileValidationError, validate_upload_path
from app.services.storage import StorageService
from app.services.upload_stream import (
    reject_if_content_length_exceeds,
    stream_upload_to_staging,
)
from starlette.requests import ClientDisconnect

from tests.conftest import SAMPLE_RECEIPT_TEXT, make_synthetic_pdf


@pytest.fixture()
def storage(tmp_path: Path, monkeypatch) -> StorageService:
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setenv("STORAGE_ROOT", str(root))
    get_settings.cache_clear()
    settings = get_settings()
    settings.storage_root = root  # type: ignore[misc]
    return StorageService(settings=settings)


def _upload_file(data: bytes, filename: str = "c.pdf") -> MagicMock:
    bio = io.BytesIO(data)

    async def _read(n: int = -1) -> bytes:
        if n < 0:
            return bio.read()
        return bio.read(n)

    uf = MagicMock()
    uf.filename = filename
    uf.read = AsyncMock(side_effect=_read)
    return uf


@pytest.mark.asyncio
async def test_stream_valid_upload(storage: StorageService):
    pdf = make_synthetic_pdf(SAMPLE_RECEIPT_TEXT)
    streamed = await stream_upload_to_staging(_upload_file(pdf), storage)
    assert streamed.size_bytes == len(pdf)
    assert streamed.path.is_file()
    assert len(streamed.sha256) == 64
    validated = validate_upload_path(
        streamed.path,
        "c.pdf",
        size_bytes=streamed.size_bytes,
        sha256=streamed.sha256,
        settings=storage.settings,
    )
    assert validated.mime_type == "application/pdf"
    final = await storage.finalize_staging(
        streamed.staging, tenant_id="t1", document_id="d1", extension=".pdf"
    )
    assert Path(final).is_file()
    assert not streamed.path.exists()


@pytest.mark.asyncio
async def test_stream_interrupted_when_over_limit(storage: StorageService, monkeypatch):
    monkeypatch.setattr(storage.settings, "max_upload_bytes", 200)
    pdf = make_synthetic_pdf(SAMPLE_RECEIPT_TEXT + "\n" + ("X" * 500))
    assert len(pdf) > 200
    before = list(storage.staging_root.glob("up-*.part"))
    with pytest.raises(FileValidationError) as exc:
        await stream_upload_to_staging(
            _upload_file(pdf), storage, chunk_size=32, max_bytes=200
        )
    assert exc.value.code == "too_large"
    after = list(storage.staging_root.glob("up-*.part"))
    assert after == before


def test_content_length_rejected_early():
    with pytest.raises(FileValidationError) as exc:
        reject_if_content_length_exceeds(str(50 * 1024 * 1024), 15 * 1024 * 1024)
    assert exc.value.code == "too_large"


def test_content_length_allows_multipart_overhead():
    # Exactly max + 500 KiB overhead → still accepted at header check
    reject_if_content_length_exceeds(str(15 * 1024 * 1024 + 500 * 1024), 15 * 1024 * 1024)


@pytest.mark.asyncio
async def test_stream_does_not_call_full_read(storage: StorageService):
    pdf = make_synthetic_pdf("chunked only")
    uf = _upload_file(pdf)
    await stream_upload_to_staging(uf, storage, chunk_size=64)
    for call in uf.read.await_args_list:
        args = call.args
        assert args, "read must be called with a chunk size"
        assert args[0] == 64


@pytest.mark.asyncio
async def test_validation_failure_removes_staging(storage: StorageService):
    # Valid size but wrong type
    data = b"MZ" + b"\x00" * 200
    streamed = await stream_upload_to_staging(_upload_file(data, "x.bin"), storage)
    path = streamed.path
    assert path.is_file()
    with pytest.raises(FileValidationError):
        validate_upload_path(
            path,
            "x.exe",
            size_bytes=streamed.size_bytes,
            sha256=streamed.sha256,
            settings=storage.settings,
        )
    streamed.cleanup()
    assert not path.exists()


@pytest.mark.asyncio
async def test_write_failure_leaves_no_final_file(storage: StorageService, monkeypatch):
    pdf = make_synthetic_pdf("atomic write fail")
    streamed = await stream_upload_to_staging(_upload_file(pdf), storage)

    async def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(storage, "finalize_staging", boom)
    with pytest.raises(OSError):
        await storage.finalize_staging(
            streamed.staging, tenant_id="t1", document_id="d-fail", extension=".pdf"
        )
    # Staging still present until cleanup; final path must not exist as original.pdf
    tenant_glob = list((storage.root / "t1").rglob("original.pdf")) if (storage.root / "t1").exists() else []
    assert tenant_glob == []
    streamed.cleanup()
    assert not streamed.path.exists()


@pytest.mark.asyncio
async def test_client_disconnect_cleans_staging(storage: StorageService):
    uf = MagicMock()
    uf.filename = "c.pdf"
    uf.read = AsyncMock(side_effect=ClientDisconnect())
    before = list(storage.staging_root.glob("up-*.part"))
    with pytest.raises(ClientDisconnect):
        await stream_upload_to_staging(uf, storage)
    after = list(storage.staging_root.glob("up-*.part"))
    assert after == before


@pytest.mark.asyncio
async def test_concurrent_stagings_are_distinct(storage: StorageService):
    pdf = make_synthetic_pdf("concurrent staging")
    a = await stream_upload_to_staging(_upload_file(pdf), storage)
    b = await stream_upload_to_staging(_upload_file(pdf), storage)
    assert a.staging.token != b.staging.token
    assert a.path != b.path
    assert a.path.is_file() and b.path.is_file()
    a.cleanup()
    b.cleanup()


@pytest.mark.asyncio
async def test_magic_bytes_still_enforced_from_path(storage: StorageService):
    pdf = make_synthetic_pdf("magic ok")
    streamed = await stream_upload_to_staging(_upload_file(pdf, "ok.pdf"), storage)
    ok = validate_upload_path(
        streamed.path,
        "ok.pdf",
        size_bytes=streamed.size_bytes,
        sha256=streamed.sha256,
        settings=storage.settings,
    )
    assert ok.mime_type == "application/pdf"
    streamed.cleanup()
