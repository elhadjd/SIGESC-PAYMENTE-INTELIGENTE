"""Deterministic verification engine.

A documentary match NEVER means financial confirmation.
financial_verification_status stays PENDING until an authorized financial source confirms.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation

from app.engines.extraction.fields import ExtractedFieldData
from app.models.enums import CheckResult, FinancialVerificationStatus


@dataclass
class CheckOutcome:
    check_name: str
    result: str
    expected_value: str | None = None
    actual_value: str | None = None
    message: str | None = None
    score: float | None = None


@dataclass
class ExpectedPayment:
    amount: str | None = None
    currency: str | None = None
    beneficiary: str | None = None
    account: str | None = None
    reference: str | None = None
    date: str | None = None


@dataclass
class VerificationOutcome:
    checks: list[CheckOutcome] = field(default_factory=list)
    # Documentary match assessment — NOT financial confirmation
    documentary_status: str = FinancialVerificationStatus.PENDING.value
    # Always PENDING for financial confirmation in Phase 1
    financial_verification_status: str = FinancialVerificationStatus.PENDING.value


def _norm_name(value: str) -> str:
    value = unicodedata.normalize("NFKD", value)
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = value.lower().strip()
    value = re.sub(r"[^a-z0-9\s]", "", value)
    return re.sub(r"\s+", " ", value)


def _norm_account(value: str) -> str:
    return re.sub(r"[\s\-]", "", value).upper()


def _parse_amount(value: str) -> Decimal | None:
    try:
        cleaned = value.replace(" ", "").replace(",", ".")
        # handle thousand separators already normalized by extractor
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def _field_map(fields: list[ExtractedFieldData]) -> dict[str, ExtractedFieldData]:
    return {f.field_name: f for f in fields if f.field_value}


def _parse_date_loose(value: str) -> datetime | None:
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d", "%d/%m/%y"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
    return None


class VerificationEngine:
    """Compare extracted fields against expected payment data."""

    def verify(
        self,
        fields: list[ExtractedFieldData],
        expected: ExpectedPayment,
        *,
        duplicate_hash: bool = False,
        duplicate_reference: bool = False,
        duplicate_reference_id: str | None = None,
    ) -> VerificationOutcome:
        fmap = _field_map(fields)
        checks: list[CheckOutcome] = []

        checks.append(self._check_amount(fmap.get("amount"), expected.amount))
        checks.append(self._check_currency(fmap.get("currency"), expected.currency))
        checks.append(self._check_beneficiary(fmap.get("beneficiary_name"), expected.beneficiary))
        checks.append(self._check_account(fmap.get("destination_account"), expected.account))
        checks.append(self._check_date(fmap.get("date"), expected.date))
        checks.append(self._check_reference_presence(fmap.get("reference"), expected.reference))
        checks.append(
            CheckOutcome(
                check_name="duplicate_hash",
                result=CheckResult.FAIL.value if duplicate_hash else CheckResult.PASS.value,
                message=(
                    "Identical document (SHA-256) already exists for this tenant"
                    if duplicate_hash
                    else "No SHA-256 duplicate detected"
                ),
                score=0.0 if duplicate_hash else 1.0,
            )
        )
        # Do not expose foreign document IDs to API consumers
        _ = duplicate_reference_id
        checks.append(
            CheckOutcome(
                check_name="duplicate_transaction_reference",
                result=CheckResult.FAIL.value if duplicate_reference else CheckResult.PASS.value,
                actual_value=None,
                message=(
                    "Transaction reference already used within this tenant"
                    if duplicate_reference
                    else "No duplicate transaction reference detected"
                ),
                score=0.0 if duplicate_reference else 1.0,
            )
        )

        documentary = self._aggregate_documentary(checks, expected)
        return VerificationOutcome(
            checks=checks,
            documentary_status=documentary,
            financial_verification_status=FinancialVerificationStatus.PENDING.value,
        )

    def _check_amount(
        self, actual: ExtractedFieldData | None, expected: str | None
    ) -> CheckOutcome:
        if expected is None:
            return CheckOutcome(
                check_name="amount_match",
                result=CheckResult.SKIP.value,
                message="No expected amount provided",
            )
        if actual is None or not actual.field_value:
            return CheckOutcome(
                check_name="amount_match",
                result=CheckResult.FAIL.value,
                expected_value=expected,
                message="Amount not extracted",
                score=0.0,
            )
        exp = _parse_amount(expected)
        act = _parse_amount(actual.field_value)
        if exp is None or act is None:
            return CheckOutcome(
                check_name="amount_match",
                result=CheckResult.WARN.value,
                expected_value=expected,
                actual_value=actual.field_value,
                message="Could not parse amounts for comparison",
                score=0.5,
            )
        match = exp == act
        return CheckOutcome(
            check_name="amount_match",
            result=CheckResult.PASS.value if match else CheckResult.FAIL.value,
            expected_value=str(exp),
            actual_value=str(act),
            message="Amount matches" if match else "Amount mismatch",
            score=1.0 if match else 0.0,
        )

    def _check_currency(
        self, actual: ExtractedFieldData | None, expected: str | None
    ) -> CheckOutcome:
        if expected is None:
            return CheckOutcome(
                check_name="currency_match",
                result=CheckResult.SKIP.value,
                message="No expected currency provided",
            )
        if actual is None or not actual.field_value:
            return CheckOutcome(
                check_name="currency_match",
                result=CheckResult.FAIL.value,
                expected_value=expected.upper(),
                message="Currency not extracted",
                score=0.0,
            )
        match = actual.field_value.upper() == expected.upper()
        return CheckOutcome(
            check_name="currency_match",
            result=CheckResult.PASS.value if match else CheckResult.FAIL.value,
            expected_value=expected.upper(),
            actual_value=actual.field_value.upper(),
            message="Currency matches" if match else "Currency mismatch",
            score=1.0 if match else 0.0,
        )

    def _check_beneficiary(
        self, actual: ExtractedFieldData | None, expected: str | None
    ) -> CheckOutcome:
        if expected is None:
            return CheckOutcome(
                check_name="beneficiary_match",
                result=CheckResult.SKIP.value,
                message="No expected beneficiary provided",
            )
        if actual is None or not actual.field_value:
            return CheckOutcome(
                check_name="beneficiary_match",
                result=CheckResult.FAIL.value,
                expected_value=expected,
                message="Beneficiary not extracted",
                score=0.0,
            )
        en = _norm_name(expected)
        an = _norm_name(actual.field_value)
        match = en == an or en in an or an in en
        return CheckOutcome(
            check_name="beneficiary_match",
            result=CheckResult.PASS.value if match else CheckResult.FAIL.value,
            expected_value=expected,
            actual_value=actual.field_value,
            message="Beneficiary matches" if match else "Beneficiary mismatch",
            score=1.0 if match else 0.0,
        )

    def _check_account(
        self, actual: ExtractedFieldData | None, expected: str | None
    ) -> CheckOutcome:
        if expected is None:
            return CheckOutcome(
                check_name="beneficiary_account_match",
                result=CheckResult.SKIP.value,
                message="No expected beneficiary account provided",
            )
        if actual is None or not actual.field_value:
            return CheckOutcome(
                check_name="beneficiary_account_match",
                result=CheckResult.FAIL.value,
                expected_value=expected,
                message="Destination account not extracted",
                score=0.0,
            )
        match = _norm_account(actual.field_value) == _norm_account(expected)
        return CheckOutcome(
            check_name="beneficiary_account_match",
            result=CheckResult.PASS.value if match else CheckResult.FAIL.value,
            expected_value=expected,
            actual_value=actual.field_value,
            message="Account matches" if match else "Account mismatch",
            score=1.0 if match else 0.0,
        )

    def _check_date(
        self, actual: ExtractedFieldData | None, expected: str | None
    ) -> CheckOutcome:
        if expected is None:
            return CheckOutcome(
                check_name="date_compatibility",
                result=CheckResult.SKIP.value,
                message="No expected date provided",
            )
        if actual is None or not actual.field_value:
            return CheckOutcome(
                check_name="date_compatibility",
                result=CheckResult.WARN.value,
                expected_value=expected,
                message="Date not extracted",
                score=0.3,
            )
        ed = _parse_date_loose(expected)
        ad = _parse_date_loose(actual.field_value)
        if ed is None or ad is None:
            return CheckOutcome(
                check_name="date_compatibility",
                result=CheckResult.WARN.value,
                expected_value=expected,
                actual_value=actual.field_value,
                message="Could not parse dates",
                score=0.5,
            )
        delta = abs((ed.date() - ad.date()).days)
        ok = delta <= 3
        return CheckOutcome(
            check_name="date_compatibility",
            result=CheckResult.PASS.value if ok else CheckResult.FAIL.value,
            expected_value=expected,
            actual_value=actual.field_value,
            message=f"Dates within {delta} day(s)" if ok else f"Dates differ by {delta} day(s)",
            score=1.0 if ok else 0.0,
        )

    def _check_reference_presence(
        self, actual: ExtractedFieldData | None, expected: str | None
    ) -> CheckOutcome:
        has_extracted = bool(actual and actual.field_value)
        if expected:
            if not has_extracted:
                return CheckOutcome(
                    check_name="reference_presence",
                    result=CheckResult.FAIL.value,
                    expected_value=expected,
                    message="Expected reference not found in document",
                    score=0.0,
                )
            match = expected.strip().upper() in actual.field_value.strip().upper()  # type: ignore[union-attr]
            return CheckOutcome(
                check_name="reference_presence",
                result=CheckResult.PASS.value if match else CheckResult.FAIL.value,
                expected_value=expected,
                actual_value=actual.field_value if actual else None,
                message="Reference present and matches" if match else "Reference mismatch",
                score=1.0 if match else 0.0,
            )
        return CheckOutcome(
            check_name="reference_presence",
            result=CheckResult.PASS.value if has_extracted else CheckResult.WARN.value,
            actual_value=actual.field_value if actual else None,
            message="Reference found" if has_extracted else "No reference extracted",
            score=1.0 if has_extracted else 0.4,
        )

    def _aggregate_documentary(
        self, checks: list[CheckOutcome], expected: ExpectedPayment
    ) -> str:
        relevant = [c for c in checks if c.result != CheckResult.SKIP.value]
        if not relevant:
            return FinancialVerificationStatus.INCONCLUSIVE.value
        if any(c.check_name.startswith("duplicate") and c.result == CheckResult.FAIL.value for c in checks):
            return FinancialVerificationStatus.MISMATCH.value
        scored = [c for c in relevant if c.score is not None and c.check_name not in {
            "duplicate_hash",
            "duplicate_transaction_reference",
        }]
        if not scored:
            return FinancialVerificationStatus.INCONCLUSIVE.value
        fails = [c for c in scored if c.result == CheckResult.FAIL.value]
        if not fails:
            # Documentary match only — financial status remains PENDING
            return FinancialVerificationStatus.MATCHED.value
        if len(fails) >= max(1, len(scored) // 2):
            return FinancialVerificationStatus.MISMATCH.value
        return FinancialVerificationStatus.INCONCLUSIVE.value
