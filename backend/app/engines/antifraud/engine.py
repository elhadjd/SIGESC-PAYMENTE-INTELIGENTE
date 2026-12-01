"""Initial antifraud engine.

Visual/metadata differences alone must NEVER definitively classify a document
as fraudulent — they contribute explainable risk indicators only.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

import imagehash
from PIL import Image

from app.engines.extraction.fields import ExtractedFieldData
from app.engines.verification.engine import CheckOutcome
from app.models.enums import AlertSeverity, CheckResult


@dataclass
class FraudAlertData:
    alert_code: str
    severity: str
    message: str
    evidence: str | None = None
    score_contribution: float = 0.0


@dataclass
class AntifraudOutcome:
    fraud_risk_score: float
    alerts: list[FraudAlertData] = field(default_factory=list)
    perceptual_hash: str | None = None


class AntifraudEngine:
    def analyze(
        self,
        *,
        content: bytes,
        mime_type: str,
        sha256: str,
        fields: list[ExtractedFieldData],
        verification_checks: list[CheckOutcome],
        duplicate_hash: bool,
        near_duplicate_phash: bool = False,
        near_duplicate_id: str | None = None,
        duplicate_reference: bool = False,
        inconsistencies: list[str] | None = None,
    ) -> AntifraudOutcome:
        alerts: list[FraudAlertData] = []
        score = 0.0
        phash = self.compute_phash(content, mime_type)

        if duplicate_hash:
            alerts.append(
                FraudAlertData(
                    alert_code="IDENTICAL_FILE_HASH",
                    severity=AlertSeverity.HIGH.value,
                    message="An identical file (SHA-256) was previously submitted",
                    evidence=sha256[:16] + "…",
                    score_contribution=0.35,
                )
            )
            score += 0.35

        if near_duplicate_phash:
            # Never embed foreign document IDs in consumer-visible evidence
            _ = near_duplicate_id  # retained for internal callers; not exposed
            alerts.append(
                FraudAlertData(
                    alert_code="PERCEPTUAL_NEAR_DUPLICATE",
                    severity=AlertSeverity.MEDIUM.value,
                    message=(
                        "Visually similar image detected via perceptual hashing. "
                        "This is an indicator only — not a definitive fraud classification."
                    ),
                    evidence="near_duplicate_detected_in_tenant",
                    score_contribution=0.15,
                )
            )
            score += 0.15

        if duplicate_reference:
            alerts.append(
                FraudAlertData(
                    alert_code="REPEATED_TRANSACTION_REFERENCE",
                    severity=AlertSeverity.HIGH.value,
                    message="The same transaction reference was used on another document",
                    evidence="duplicate_reference_in_tenant",
                    score_contribution=0.30,
                )
            )
            score += 0.30

        for check in verification_checks:
            if check.result == CheckResult.FAIL.value and check.check_name in {
                "amount_match",
                "beneficiary_match",
                "beneficiary_account_match",
                "currency_match",
            }:
                alerts.append(
                    FraudAlertData(
                        alert_code=f"INCONSISTENCY_{check.check_name.upper()}",
                        severity=AlertSeverity.MEDIUM.value,
                        message=check.message or f"Failed check: {check.check_name}",
                        evidence=f"expected={check.expected_value}; actual={check.actual_value}",
                        score_contribution=0.10,
                    )
                )
                score += 0.10

        for note in inconsistencies or []:
            alerts.append(
                FraudAlertData(
                    alert_code="DOCUMENT_INCONSISTENCY",
                    severity=AlertSeverity.LOW.value,
                    message=note,
                    score_contribution=0.05,
                )
            )
            score += 0.05

        # Low extraction quality is a risk indicator, not proof of fraud
        fmap = {f.field_name: f for f in fields}
        if "amount" not in fmap and "reference" not in fmap:
            alerts.append(
                FraudAlertData(
                    alert_code="LOW_EXTRACTION_COVERAGE",
                    severity=AlertSeverity.LOW.value,
                    message="Key financial fields could not be extracted",
                    score_contribution=0.08,
                )
            )
            score += 0.08

        return AntifraudOutcome(
            fraud_risk_score=round(min(score, 1.0), 4),
            alerts=alerts,
            perceptual_hash=phash,
        )

    @staticmethod
    def compute_phash(content: bytes, mime_type: str) -> str | None:
        if not mime_type.startswith("image/"):
            return None
        try:
            img = Image.open(io.BytesIO(content))
            return str(imagehash.phash(img))
        except Exception:
            return None
