"""Verification engine tests."""

from app.engines.extraction.fields import ExtractedFieldData
from app.engines.verification.engine import ExpectedPayment, VerificationEngine
from app.models.enums import CheckResult, FinancialVerificationStatus


def _fields(**kwargs: str) -> list[ExtractedFieldData]:
    return [
        ExtractedFieldData(
            field_name=k,
            field_value=v,
            confidence=0.9,
            page_number=1,
            evidence_text=v,
            source="test",
        )
        for k, v in kwargs.items()
    ]


def test_amount_and_beneficiary_match():
    engine = VerificationEngine()
    outcome = engine.verify(
        _fields(
            amount="15000.00",
            currency="AOA",
            beneficiary_name="ZYVO Lda",
            destination_account="9876543210",
            reference="REF-TEST-001",
            date="15/03/2026",
        ),
        ExpectedPayment(
            amount="15000.00",
            currency="AOA",
            beneficiary="ZYVO Lda",
            account="9876543210",
            reference="REF-TEST-001",
            date="15/03/2026",
        ),
    )
    by_name = {c.check_name: c for c in outcome.checks}
    assert by_name["amount_match"].result == CheckResult.PASS.value
    assert by_name["beneficiary_match"].result == CheckResult.PASS.value
    assert by_name["beneficiary_account_match"].result == CheckResult.PASS.value
    assert outcome.documentary_status == FinancialVerificationStatus.MATCHED.value
    # Financial confirmation must remain PENDING
    assert outcome.financial_verification_status == FinancialVerificationStatus.PENDING.value


def test_amount_mismatch():
    engine = VerificationEngine()
    outcome = engine.verify(
        _fields(amount="100.00", currency="AOA"),
        ExpectedPayment(amount="200.00", currency="AOA"),
    )
    by_name = {c.check_name: c for c in outcome.checks}
    assert by_name["amount_match"].result == CheckResult.FAIL.value


def test_duplicate_reference_check():
    engine = VerificationEngine()
    outcome = engine.verify(
        _fields(reference="REF-1"),
        ExpectedPayment(),
        duplicate_reference=True,
        duplicate_reference_id="doc-other",
    )
    by_name = {c.check_name: c for c in outcome.checks}
    assert by_name["duplicate_transaction_reference"].result == CheckResult.FAIL.value
    assert by_name["duplicate_transaction_reference"].actual_value is None
    assert "doc-other" not in (by_name["duplicate_transaction_reference"].message or "")
