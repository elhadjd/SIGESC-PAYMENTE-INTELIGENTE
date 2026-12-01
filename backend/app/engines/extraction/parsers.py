"""Deterministic parsers that interpret OCR/plain text into financial fields.

Extraction (getting text) is separate from interpretation (this module).
Missing fields are left as None — never invented.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.engines.extraction.fields import ExtractedFieldData


@dataclass
class ParseContext:
    text: str
    page_number: int | None
    confidence: float | None
    source: str


# Patterns tuned for AO/PT-style payment receipts (synthetic tests)
_AMOUNT_PATTERNS = [
    re.compile(
        r"(?i)(?:valor|montante|amount|importe)\s*[:\-]?\s*"
        r"([0-9]{1,3}(?:[.\s][0-9]{3})*(?:[.,][0-9]{2})|[0-9]+[.,][0-9]{2})"
    ),
    re.compile(r"(?i)(?:AOA|KZ|USD|EUR)\s*([0-9]{1,3}(?:[.\s][0-9]{3})*(?:[.,][0-9]{2}))"),
    re.compile(r"([0-9]{1,3}(?:[.\s][0-9]{3})*[.,][0-9]{2})\s*(?:AOA|KZ|USD|EUR)"),
]

_CURRENCY_PATTERNS = [
    re.compile(r"\b(AOA|KZ|USD|EUR|BRL)\b", re.IGNORECASE),
]

_DATE_PATTERNS = [
    re.compile(
        r"(?i)(?:data|date)\s*[:\-]?\s*(\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4})"
    ),
    re.compile(r"\b(\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4})\b"),
]

_TIME_PATTERNS = [
    re.compile(r"(?i)(?:hora|time)\s*[:\-]?\s*(\d{1,2}:\d{2}(?::\d{2})?)"),
    re.compile(r"\b(\d{1,2}:\d{2}:\d{2})\b"),
]

_REFERENCE_PATTERNS = [
    re.compile(
        r"(?i)(?:refer[eê]ncia|reference|ref\.?)\s*[:\-]?\s*([A-Z0-9\-/]{4,40})"
    ),
]

_TX_PATTERNS = [
    re.compile(
        r"(?i)(?:id(?:entificador)?\s*(?:da\s*)?transa[cç][aã]o|transaction\s*id|"
        r"n[uú]mero\s*(?:da\s*)?opera[cç][aã]o|comprovativo)\s*[:\-]?\s*([A-Z0-9\-/]{4,40})"
    ),
]

_BENEFICIARY_PATTERNS = [
    re.compile(
        r"(?i)(?:benefici[aá]rio|destino|destino\s*nome|payee)\s*[:\-]?\s*(.+)"
    ),
]

_PAYER_PATTERNS = [
    re.compile(
        r"(?i)(?:ordenante|pagador|origem\s*nome|payer|de)\s*[:\-]?\s*(.+)"
    ),
]

_ACCOUNT_DEST_PATTERNS = [
    re.compile(
        r"(?i)(?:conta\s*(?:destino|benefici[aá]rio)|destination\s*account|"
        r"iban\s*destino)\s*[:\-]?\s*([A-Z0-9\s]{8,34})"
    ),
]

_ACCOUNT_ORIGIN_PATTERNS = [
    re.compile(
        r"(?i)(?:conta\s*(?:origem|ordenante)|origin\s*account|"
        r"iban\s*origem)\s*[:\-]?\s*([A-Z0-9\s]{8,34})"
    ),
]

_BANK_ORIGIN_PATTERNS = [
    re.compile(r"(?i)(?:banco\s*(?:origem|ordenante)|origin\s*bank)\s*[:\-]?\s*(.+)"),
]

_BANK_DEST_PATTERNS = [
    re.compile(
        r"(?i)(?:banco\s*(?:destino|benefici[aá]rio)|beneficiary\s*bank)\s*[:\-]?\s*(.+)"
    ),
]


def _first_match(patterns: list[re.Pattern[str]], text: str) -> tuple[str | None, str | None]:
    for pattern in patterns:
        m = pattern.search(text)
        if m:
            value = m.group(1).strip()
            # truncate noisy line captures
            value = value.split("\n")[0].strip()[:255]
            if value:
                return value, m.group(0).strip()[:500]
    return None, None


def _normalize_amount(raw: str) -> str:
    cleaned = raw.replace(" ", "").replace("\u00a0", "")
    # 1.234.567,89 or 1,234,567.89
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts[-1]) == 2:
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    return cleaned


def parse_fields(ctx: ParseContext) -> list[ExtractedFieldData]:
    """Interpret free text into structured fields. Absent fields are omitted."""
    results: list[ExtractedFieldData] = []

    def add(name: str, value: str | None, evidence: str | None, conf_scale: float = 1.0) -> None:
        if value is None:
            return
        conf = None if ctx.confidence is None else round(ctx.confidence * conf_scale, 4)
        results.append(
            ExtractedFieldData(
                field_name=name,
                field_value=value,
                confidence=conf,
                page_number=ctx.page_number,
                evidence_text=evidence,
                source=ctx.source,
            )
        )

    amount_raw, amount_ev = _first_match(_AMOUNT_PATTERNS, ctx.text)
    if amount_raw:
        add("amount", _normalize_amount(amount_raw), amount_ev)

    currency, cur_ev = _first_match(_CURRENCY_PATTERNS, ctx.text)
    if currency:
        add("currency", currency.upper().replace("KZ", "AOA"), cur_ev)

    date_v, date_ev = _first_match(_DATE_PATTERNS, ctx.text)
    add("date", date_v, date_ev)

    time_v, time_ev = _first_match(_TIME_PATTERNS, ctx.text)
    add("time", time_v, time_ev)

    ref_v, ref_ev = _first_match(_REFERENCE_PATTERNS, ctx.text)
    add("reference", ref_v, ref_ev)

    tx_v, tx_ev = _first_match(_TX_PATTERNS, ctx.text)
    add("transaction_id", tx_v, tx_ev)

    ben_v, ben_ev = _first_match(_BENEFICIARY_PATTERNS, ctx.text)
    add("beneficiary_name", ben_v, ben_ev, 0.9)

    pay_v, pay_ev = _first_match(_PAYER_PATTERNS, ctx.text)
    add("payer_name", pay_v, pay_ev, 0.9)

    dest_acc, dest_ev = _first_match(_ACCOUNT_DEST_PATTERNS, ctx.text)
    if dest_acc:
        add("destination_account", re.sub(r"\s+", "", dest_acc), dest_ev)

    orig_acc, orig_ev = _first_match(_ACCOUNT_ORIGIN_PATTERNS, ctx.text)
    if orig_acc:
        add("origin_account", re.sub(r"\s+", "", orig_acc), orig_ev)

    bank_o, bank_o_ev = _first_match(_BANK_ORIGIN_PATTERNS, ctx.text)
    add("origin_bank", bank_o, bank_o_ev)

    bank_d, bank_d_ev = _first_match(_BANK_DEST_PATTERNS, ctx.text)
    add("beneficiary_bank", bank_d, bank_d_ev)

    return results
