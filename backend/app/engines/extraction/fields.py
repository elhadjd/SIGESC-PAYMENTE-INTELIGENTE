"""Standardized extracted field structure — never invent missing values."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ExtractedFieldData:
    field_name: str
    field_value: str | None
    confidence: float | None
    page_number: int | None
    evidence_text: str | None
    source: str = "ocr"


# Canonical field names the platform attempts to extract
FIELD_NAMES = [
    "origin_bank",
    "payer_name",
    "beneficiary_name",
    "beneficiary_bank",
    "origin_account",
    "destination_account",
    "amount",
    "currency",
    "date",
    "time",
    "reference",
    "transaction_id",
]
