#!/usr/bin/env bash
# Smoke test: login not required — uses API key to upload a synthetic PDF.
set -euo pipefail
API="${API:-http://127.0.0.1:18100/api/v1}"
KEY="${API_KEY:?Set API_KEY}"
TMP="$(mktemp /tmp/zpi-smoke-XXXX.pdf)"
python3 - <<'PY' > "$TMP"
import fitz
doc = fitz.open()
page = doc.new_page()
page.insert_text((50, 72), "Beneficiario: ZYVO\nValor: 100,00 AOA\nReferencia: SMOKE-1\nData: 01/01/2026")
doc.save("/dev/stdout")
doc.close()
PY
curl -fsS -X POST "$API/documents" \
  -H "X-API-Key: $KEY" \
  -F "file=@${TMP};type=application/pdf" \
  -F "expected_amount=100.00" \
  -F "expected_currency=AOA"
echo
rm -f "$TMP"
