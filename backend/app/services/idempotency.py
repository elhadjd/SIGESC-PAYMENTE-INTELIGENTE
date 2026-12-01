"""Idempotency fingerprint helpers for document intake."""

from __future__ import annotations

import hashlib
from typing import Any

from app.models.document import Document


def _norm(value: str | None) -> str:
    if value is None:
        return ""
    return value.strip()


def build_request_fingerprint(
    *,
    content_sha256: str,
    external_reference: str | None = None,
    expected_amount: str | None = None,
    expected_currency: str | None = None,
    expected_beneficiary: str | None = None,
    expected_account: str | None = None,
    expected_reference: str | None = None,
    expected_date: str | None = None,
) -> str:
    """
    Fingerprint of content + relevant request metadata.

    Used to detect same idempotency key with a conflicting payload (HTTP 409).
    """
    parts = [
        content_sha256.lower(),
        _norm(external_reference),
        _norm(expected_amount),
        _norm(expected_currency).upper(),
        _norm(expected_beneficiary).lower(),
        _norm(expected_account).replace(" ", "").upper(),
        _norm(expected_reference).upper(),
        _norm(expected_date),
    ]
    raw = "|".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def document_request_fingerprint(document: Document) -> str:
    return build_request_fingerprint(
        content_sha256=document.sha256,
        external_reference=document.external_reference,
        expected_amount=document.expected_amount,
        expected_currency=document.expected_currency,
        expected_beneficiary=document.expected_beneficiary,
        expected_account=document.expected_account,
        expected_reference=document.expected_reference,
        expected_date=document.expected_date,
    )


def fingerprints_match(existing: Document, *, content_sha256: str, meta: dict[str, Any]) -> bool:
    expected = build_request_fingerprint(
        content_sha256=content_sha256,
        external_reference=meta.get("external_reference"),
        expected_amount=meta.get("expected_amount"),
        expected_currency=meta.get("expected_currency"),
        expected_beneficiary=meta.get("expected_beneficiary"),
        expected_account=meta.get("expected_account"),
        expected_reference=meta.get("expected_reference"),
        expected_date=meta.get("expected_date"),
    )
    return document_request_fingerprint(existing) == expected
