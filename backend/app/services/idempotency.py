"""Idempotency fingerprint helpers for document intake (Sprint A1.1)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from app.models.document import Document

# Stable field order for documentation; serialization still uses sort_keys=True.
FINGERPRINT_FIELDS = (
    "content_sha256",
    "external_reference",
    "expected_amount",
    "expected_currency",
    "expected_beneficiary",
    "expected_account",
    "expected_reference",
    "expected_date",
)


def _norm_text(value: str | None) -> str | None:
    """Normalize optional text: None/blank → None; otherwise strip."""
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def normalize_fingerprint_payload(
    *,
    content_sha256: str,
    external_reference: str | None = None,
    expected_amount: str | None = None,
    expected_currency: str | None = None,
    expected_beneficiary: str | None = None,
    expected_account: str | None = None,
    expected_reference: str | None = None,
    expected_date: str | None = None,
) -> dict[str, str | None]:
    """
    Build a named, normalized payload for deterministic fingerprinting.

    Normalization rules (applied consistently on intake and stored documents):
    - content_sha256: lowercase hex
    - expected_currency / expected_reference: uppercased when present
    - expected_beneficiary: lowercased when present
    - expected_account: remove spaces, uppercase when present
    - other text fields: strip; empty → null
    """
    currency = _norm_text(expected_currency)
    beneficiary = _norm_text(expected_beneficiary)
    account = _norm_text(expected_account)
    reference = _norm_text(expected_reference)

    return {
        "content_sha256": content_sha256.strip().lower(),
        "external_reference": _norm_text(external_reference),
        "expected_amount": _norm_text(expected_amount),
        "expected_currency": currency.upper() if currency is not None else None,
        "expected_beneficiary": beneficiary.lower() if beneficiary is not None else None,
        "expected_account": account.replace(" ", "").upper() if account is not None else None,
        "expected_reference": reference.upper() if reference is not None else None,
        "expected_date": _norm_text(expected_date),
    }


def canonical_fingerprint_json(payload: dict[str, str | None]) -> str:
    """Deterministic JSON: sorted keys, compact separators, UTF-8 safe."""
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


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
    SHA-256 of the canonical JSON representation of content + request metadata.

    Used to detect same idempotency key with a conflicting payload (HTTP 409).
    Scope of uniqueness remains (tenant_id, application_id, idempotency_key).
    """
    payload = normalize_fingerprint_payload(
        content_sha256=content_sha256,
        external_reference=external_reference,
        expected_amount=expected_amount,
        expected_currency=expected_currency,
        expected_beneficiary=expected_beneficiary,
        expected_account=expected_account,
        expected_reference=expected_reference,
        expected_date=expected_date,
    )
    raw = canonical_fingerprint_json(payload)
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
