"""Sprint A2.1 — API-level streaming upload behaviour."""

from __future__ import annotations

from pathlib import Path

from app.config import get_settings

from tests.conftest import SAMPLE_RECEIPT_TEXT, make_synthetic_pdf


def test_valid_upload_still_works(client, application_with_key, storage_root):
    _, api_key = application_with_key
    pdf = make_synthetic_pdf(SAMPLE_RECEIPT_TEXT + "\nA21-OK")
    r = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("ok.pdf", pdf, "application/pdf")},
        data={"expected_amount": "10.00"},
    )
    assert r.status_code == 202
    body = r.json()
    assert body["status"] == "QUEUED"
    assert len(body["sha256"]) == 64
    # Final file under tenant tree, not leftover staging
    finals = list(Path(storage_root).rglob("original.pdf"))
    assert len(finals) == 1
    assert not list(Path(storage_root).joinpath(".staging").glob("up-*.part"))


def test_oversized_upload_rejected(client, application_with_key, storage_root, monkeypatch):
    _, api_key = application_with_key
    settings = get_settings()
    monkeypatch.setattr(settings, "max_upload_bytes", 500)
    pdf = make_synthetic_pdf(SAMPLE_RECEIPT_TEXT + ("\n" + "Y" * 2000))
    assert len(pdf) > 500
    r = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("big.pdf", pdf, "application/pdf")},
    )
    assert r.status_code == 400
    assert "maximum" in r.json()["detail"].lower() or "exceed" in r.json()["detail"].lower()
    assert list(Path(storage_root).rglob("original.pdf")) == []
    staging = Path(storage_root) / ".staging"
    if staging.exists():
        assert list(staging.glob("up-*.part")) == []


def test_idempotent_replay_still_works(client, application_with_key, storage_root):
    _, api_key = application_with_key
    pdf = make_synthetic_pdf("a21 idempotent")
    data = {"idempotency_key": "a21-key", "expected_amount": "1.00"}
    r1 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data=data,
    )
    r2 = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("a.pdf", pdf, "application/pdf")},
        data=data,
    )
    assert r1.status_code == 202 and r2.status_code == 202
    assert r1.json()["id"] == r2.json()["id"]
    assert len(list(Path(storage_root).rglob("original.pdf"))) == 1


def test_invalid_mime_cleans_staging(client, application_with_key, storage_root):
    _, api_key = application_with_key
    r = client.post(
        "/api/v1/documents",
        headers={"X-API-Key": api_key},
        files={"file": ("x.bin", b"MZ" + b"\x00" * 100, "application/octet-stream")},
    )
    assert r.status_code == 400
    staging = Path(storage_root) / ".staging"
    if staging.exists():
        assert list(staging.glob("up-*.part")) == []
    assert list(Path(storage_root).rglob("original*")) == []
