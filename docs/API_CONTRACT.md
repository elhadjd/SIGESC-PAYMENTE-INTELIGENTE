# API contract — document intake (Sprint A1)

## `POST /api/v1/documents`

**Auth:** application API key (`X-API-Key` or Bearer API key)

**Body:** `multipart/form-data`

| Field | Required | Notes |
|-------|----------|-------|
| `file` | yes | PDF / JPG / JPEG / PNG / WEBP |
| `idempotency_key` | no | Also accepted via header `Idempotency-Key` |
| `external_reference` | no | Included in idempotency fingerprint |
| `expected_amount` | no | Included in fingerprint |
| `expected_currency` | no | Included in fingerprint |
| `expected_beneficiary` | no | Included in fingerprint |
| `expected_account` | no | Included in fingerprint |
| `expected_reference` | no | Included in fingerprint |
| `expected_date` | no | Included in fingerprint |

### Responses

| Status | Meaning |
|--------|---------|
| **202** | Document accepted (new) or idempotent replay of **this application’s** document |
| **400** | Invalid file |
| **401** | Missing/invalid API key |
| **409** | Idempotency key reused with different content or expected payment metadata |
| **429** | Rate limited |

### 202 body

```json
{
  "id": "<document-uuid>",
  "status": "QUEUED",
  "sha256": "<hex>",
  "message": "Document accepted for processing",
  "analysis_id": null
}
```

Idempotent replay uses the same shape with
`"message": "Idempotent replay — existing document returned"`.

### Isolation guarantees

- The `id` returned always belongs to the authenticated `application_id`
- Same SHA uploaded by another application yields a **different** `id`
- Cross-application hash reuse never returns the other application’s document

### Idempotency fingerprint (Sprint A1.1)

Comparison uses SHA-256 over canonical JSON of content hash + expected metadata
(named keys, normalized values). Values may contain `|`, spaces, or Unicode
without ambiguous collisions.

## `GET /api/v1/documents/{id}` / `GET /api/v1/analyses/{id}`

Applications may only access resources where `application_id` matches their key.
Cross-app access returns **404** (not 403) to avoid existence leaks beyond what
the caller already knows.

`error_message` is operational only (processing failures). The internal
`duplicate_hash_in_tenant` column is **not** part of the consumer document
detail response. Antifraud for the caller’s own document appears via analysis
`fraud_alerts` / verification checks after processing.
