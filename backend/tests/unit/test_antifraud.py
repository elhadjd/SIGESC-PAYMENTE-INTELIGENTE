"""Antifraud engine tests."""

from app.engines.antifraud.engine import AntifraudEngine
from app.engines.extraction.fields import ExtractedFieldData
from app.engines.verification.engine import CheckOutcome
from app.models.enums import CheckResult

from tests.conftest import make_synthetic_image


def test_identical_hash_raises_risk():
    engine = AntifraudEngine()
    img = make_synthetic_image(["test"])
    outcome = engine.analyze(
        content=img,
        mime_type="image/png",
        sha256="abc123",
        fields=[],
        verification_checks=[],
        duplicate_hash=True,
    )
    assert outcome.fraud_risk_score >= 0.35
    assert any(a.alert_code == "IDENTICAL_FILE_HASH" for a in outcome.alerts)
    assert outcome.perceptual_hash is not None


def test_visual_difference_not_definitive_fraud():
    """Perceptual near-duplicate is an indicator, not definitive fraud."""
    engine = AntifraudEngine()
    img = make_synthetic_image(["x"])
    outcome = engine.analyze(
        content=img,
        mime_type="image/png",
        sha256="x",
        fields=[
            ExtractedFieldData("amount", "10.00", 0.9, 1, "10.00", "test"),
            ExtractedFieldData("reference", "R1", 0.9, 1, "R1", "test"),
        ],
        verification_checks=[
            CheckOutcome("amount_match", CheckResult.PASS.value, score=1.0),
        ],
        duplicate_hash=False,
        near_duplicate_phash=True,
        near_duplicate_id="other",
    )
    assert any(a.alert_code == "PERCEPTUAL_NEAR_DUPLICATE" for a in outcome.alerts)
    assert outcome.fraud_risk_score < 1.0
    alert = next(a for a in outcome.alerts if a.alert_code == "PERCEPTUAL_NEAR_DUPLICATE")
    assert "not a definitive" in alert.message.lower()
    assert alert.evidence == "near_duplicate_detected_in_tenant"
    assert "other" not in (alert.evidence or "")
