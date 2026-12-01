"""Extraction and parsing tests using synthetic documents."""

from app.engines.extraction.parsers import ParseContext, parse_fields
from app.engines.extraction.pipeline import ExtractionPipeline

from tests.conftest import SAMPLE_RECEIPT_TEXT, make_synthetic_pdf


def test_parse_amount_and_currency():
    fields = parse_fields(
        ParseContext(text=SAMPLE_RECEIPT_TEXT, page_number=1, confidence=0.9, source="pdf_text")
    )
    fmap = {f.field_name: f.field_value for f in fields}
    assert fmap.get("amount") == "15000.00"
    assert fmap.get("currency") == "AOA"
    assert fmap.get("beneficiary_name")
    assert "ZYVO" in (fmap.get("beneficiary_name") or "")
    assert fmap.get("reference") == "REF-TEST-001"
    assert fmap.get("destination_account") == "9876543210"


def test_does_not_invent_missing_fields():
    fields = parse_fields(
        ParseContext(text="Hello world nothing here", page_number=1, confidence=0.5, source="ocr")
    )
    assert fields == []


def test_pdf_text_extraction():
    content = make_synthetic_pdf(SAMPLE_RECEIPT_TEXT)
    pipeline = ExtractionPipeline()
    # Bypass OCR by ensuring embedded text is usable
    result = pipeline.extract(content, "application/pdf")
    assert result.raw_text
    assert result.page_count == 1
    assert result.used_ocr is False
    names = {f.field_name for f in result.fields}
    assert "amount" in names
    assert "reference" in names
    assert result.quality_score > 0
