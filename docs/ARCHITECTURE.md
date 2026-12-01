# Architecture — ZYVO Payment Intelligence

## Overview

ZPI is an independent payment-document intelligence platform. Consumer applications
authenticate with API keys; administrators use JWT. Document processing is asynchronous
(API → Redis queue → worker).

## Document intake isolation (Sprint A1)

Three concepts are intentionally separated:

### 1. Request idempotency

Scoped to `(tenant_id, application_id, idempotency_key)`.

- Same application + same key + same content/metadata → return original document (202)
- Same application + same key + different content or expected payment fields → **HTTP 409**
- Different applications never share idempotent responses
- Different tenants never share idempotent responses

Content comparison uses SHA-256 of the file plus relevant request metadata
(`external_reference`, `expected_*` fields). See `app/services/idempotency.py`.

### 2. Document registration

Each application owns independent document rows (own IDs, analyses, permissions,
storage paths). The same file bytes may be registered by SIGESC and HOTEL as
**two separate documents**.

### 3. Antifraud hash reuse signal

If the same SHA-256 already exists under another application in the tenant, the
new document may carry a non-identifying flag (`hash_reused_in_tenant`) used by
the worker to raise an antifraud indicator. That signal **must not** expose:

- the other document ID
- the other application name
- the other document status or extracted fields

## Processing pipeline

1. Validate application API key
2. Validate file (magic bytes, size, pages)
3. Persist private file under `STORAGE_ROOT/<tenant>/…`
4. Insert document + processing job (DB constraints enforce idempotency)
5. Enqueue Redis message
6. Return HTTP 202
7. Worker extracts, verifies, scores fraud risk
8. `financial_verification_status` remains **PENDING** until an authorized financial source confirms

## Components

| Component | Role |
|-----------|------|
| `api` | FastAPI HTTP layer — no heavy OCR |
| `worker` | Redis consumer + engines |
| `db` | MySQL 8.4 |
| `redis` | Dedicated queue `zpi:document_jobs` |
| `frontend` | Admin dashboard |
