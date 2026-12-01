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

Content comparison uses a **canonical JSON fingerprint** (named fields,
normalized values, `sort_keys=True`, compact separators, UTF-8) hashed with
SHA-256. See `app/services/idempotency.py` (Sprint A1.1). Pipe characters and
Unicode in metadata cannot create ambiguous collisions.

### 2. Document registration

Each application owns independent document rows (own IDs, analyses, permissions,
storage paths). The same file bytes may be registered by SIGESC and HOTEL as
**two separate documents**.

### 3. Antifraud hash reuse signal

If the same SHA-256 already exists under another application in the tenant, the
new document sets the boolean column `duplicate_hash_in_tenant` (Sprint A1.1).
This is **not** stored in `error_message` (reserved for operational failures).
The flag is internal / worker-facing and is **not** exposed on the consumer
document detail API. The worker may raise antifraud alerts on **this**
document’s analysis without exposing:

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
