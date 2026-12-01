"""Sprint A1.1 — canonical JSON idempotency fingerprints."""

from __future__ import annotations

import json

from app.services.idempotency import (
    build_request_fingerprint,
    canonical_fingerprint_json,
    normalize_fingerprint_payload,
)


def test_fingerprint_deterministic_and_sorted_keys():
    a = build_request_fingerprint(
        content_sha256="AbCDEF",
        expected_amount="10.00",
        expected_currency="aoa",
        external_reference="ref-1",
    )
    b = build_request_fingerprint(
        content_sha256="abcdef",
        expected_amount="10.00",
        expected_currency="AOA",
        external_reference="ref-1",
    )
    assert a == b
    assert len(a) == 64


def test_fingerprint_pipe_separator_in_values_not_ambiguous():
    """Values containing '|' must not collide with different field layouts."""
    left = build_request_fingerprint(
        content_sha256="a" * 64,
        external_reference="foo|bar",
        expected_amount="1",
    )
    right = build_request_fingerprint(
        content_sha256="a" * 64,
        external_reference="foo",
        expected_amount="bar|1",
    )
    assert left != right


def test_fingerprint_unicode_and_spaces():
    payload = normalize_fingerprint_payload(
        content_sha256="b" * 64,
        expected_beneficiary="  José  Ângelo  ",
        expected_account="  1111 2222  ",
        expected_reference="  ref-ção  ",
    )
    assert payload["expected_beneficiary"] == "josé  ângelo"
    assert payload["expected_account"] == "11112222"
    assert payload["expected_reference"] == "REF-ÇÃO"
    raw = canonical_fingerprint_json(payload)
    # Deterministic JSON: sorted keys, no spaces after separators
    assert raw == json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    # UTF-8 encoding used for hash (non-ASCII must be preserved)
    assert "José" not in raw  # lowercased
    assert "josé" in raw
    fp1 = build_request_fingerprint(
        content_sha256="b" * 64,
        expected_beneficiary="  José  Ângelo  ",
        expected_account="  1111 2222  ",
        expected_reference="  ref-ção  ",
    )
    fp2 = build_request_fingerprint(
        content_sha256="b" * 64,
        expected_beneficiary="José  Ângelo",
        expected_account="11112222",
        expected_reference="ref-ção",
    )
    assert fp1 == fp2


def test_fingerprint_null_and_blank_equivalent():
    with_none = build_request_fingerprint(
        content_sha256="c" * 64,
        external_reference=None,
        expected_amount=None,
        expected_currency=None,
    )
    with_blank = build_request_fingerprint(
        content_sha256="c" * 64,
        external_reference="   ",
        expected_amount="",
        expected_currency=None,
    )
    assert with_none == with_blank
    payload = normalize_fingerprint_payload(
        content_sha256="c" * 64,
        external_reference="   ",
        expected_amount="",
    )
    assert payload["external_reference"] is None
    assert payload["expected_amount"] is None


def test_fingerprint_different_representations_differ():
    base = dict(
        content_sha256="d" * 64,
        expected_amount="10.00",
        expected_currency="AOA",
    )
    assert build_request_fingerprint(**base) != build_request_fingerprint(
        **{**base, "expected_amount": "10.01"}
    )
    assert build_request_fingerprint(**base) != build_request_fingerprint(
        **{**base, "content_sha256": "e" * 64}
    )


def test_same_logical_request_different_spacing_matches():
    assert build_request_fingerprint(
        content_sha256="f" * 64,
        expected_currency=" aoa ",
        expected_beneficiary=" ACME Lda ",
        expected_account="12 34",
    ) == build_request_fingerprint(
        content_sha256="F" * 64,
        expected_currency="AOA",
        expected_beneficiary="acme lda",
        expected_account="1234",
    )
