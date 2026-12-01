#!/usr/bin/env python3
"""End-to-end smoke test against a running ZPI stack."""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18100/api/v1"


def call(method: str, path: str, *, data=None, headers=None, files=None):
    url = f"{API}{path}"
    hdrs = dict(headers or {})
    body = None
    if files:
        import uuid

        boundary = uuid.uuid4().hex
        parts = []
        for name, (filename, content, content_type) in files.items():
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n".encode()
                + content
                + b"\r\n"
            )
        for name, value in (data or {}).items():
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n".encode()
            )
        parts.append(f"--{boundary}--\r\n".encode())
        body = b"".join(parts)
        hdrs["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif data is not None:
        body = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw = resp.read()
        return resp.status, json.loads(raw) if raw else {}


def main() -> int:
    print("health ready…")
    for _ in range(30):
        try:
            status, body = call("GET", "/health/ready")
            if status == 200 and body.get("status") == "ready":
                break
        except Exception:
            pass
        time.sleep(1)
    else:
        print("ready check failed", file=sys.stderr)
        return 1

    try:
        call(
            "POST",
            "/auth/bootstrap",
            data={
                "bootstrap_token": "zpi-bootstrap-dev-token-phase1",
                "tenant_name": "ZYVO",
                "tenant_slug": "zyvo",
                "email": "admin@zyvo.example.com",
                "full_name": "Admin ZPI",
                "password": "ChangeMeNow123!",
            },
        )
        print("bootstrap ok")
    except urllib.error.HTTPError as exc:
        if exc.code != 409:
            raise
        print("bootstrap already done")

    _, login = call(
        "POST",
        "/auth/login",
        data={"email": "admin@zyvo.example.com", "password": "ChangeMeNow123!"},
    )
    token = login["access_token"]
    auth = {"Authorization": f"Bearer {token}"}
    print("login ok")

    _, app = call(
        "POST",
        "/applications",
        data={"name": "SIGESC", "slug": "sigesc-smoke", "description": "smoke"},
        headers=auth,
    )
    _, cred = call(
        "POST",
        f"/applications/{app['id']}/credentials",
        data={"name": "default"},
        headers=auth,
    )
    api_key = cred["api_key"]
    assert api_key.startswith("zpi_")
    print("application + credential ok")

    # synthetic PDF via PyMuPDF if available, else minimal PDF bytes
    try:
        import fitz

        doc = fitz.open()
        page = doc.new_page()
        page.insert_text(
            (50, 72),
            "Beneficiario: ZYVO Lda\nValor: 1.500,00 AOA\nReferencia: SMOKE-REF-1\n"
            "Data: 20/03/2026\nConta destino: 111122223333\nMoeda: AOA",
        )
        pdf = doc.tobytes()
        doc.close()
    except Exception:
        pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"

    _, uploaded = call(
        "POST",
        "/documents",
        files={"file": ("smoke.pdf", pdf, "application/pdf")},
        data={
            "expected_amount": "1500.00",
            "expected_currency": "AOA",
            "expected_beneficiary": "ZYVO Lda",
            "expected_account": "111122223333",
            "expected_reference": "SMOKE-REF-1",
        },
        headers={"X-API-Key": api_key},
    )
    assert uploaded["status"] == "QUEUED"
    doc_id = uploaded["id"]
    print("upload 202 ok", doc_id)

    analysis_id = None
    for _ in range(40):
        _, detail = call("GET", f"/documents/{doc_id}", headers={"X-API-Key": api_key})
        if detail["status"] in {"COMPLETED", "MANUAL_REVIEW", "FAILED"}:
            analysis_id = detail.get("latest_analysis_id")
            print("processed", detail["status"], analysis_id)
            break
        time.sleep(1)
    else:
        print("processing timeout", file=sys.stderr)
        return 1

    if not analysis_id:
        print("no analysis", file=sys.stderr)
        return 1

    _, analysis = call("GET", f"/analyses/{analysis_id}", headers={"X-API-Key": api_key})
    assert analysis["financial_verification_status"] == "PENDING"
    assert "extracted_fields" in analysis
    assert "verification_checks" in analysis
    assert "fraud_alerts" in analysis
    print(
        "analysis ok quality=",
        analysis.get("document_quality_score"),
        "risk=",
        analysis.get("fraud_risk_score"),
        "fields=",
        len(analysis["extracted_fields"]),
    )
    print("SMOKE PASS")
    return 0


if __name__ == "__main__":
    # Ensure backend venv pymupdf on path when run from host
    venv_site = Path(__file__).resolve().parents[1] / "backend" / ".venv" / "lib"
    for p in venv_site.glob("python*/site-packages"):
        sys.path.insert(0, str(p))
    raise SystemExit(main())
