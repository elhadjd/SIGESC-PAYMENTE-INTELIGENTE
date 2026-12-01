# Database — documents, constraints, migrations

## Documents table — Sprint A1 constraints

### Previous (Phase 1 / migration 001)

```text
UNIQUE uq_document_tenant_sha256 (tenant_id, sha256)
```

This incorrectly forced a single document row per file hash inside a tenant and
caused cross-application metadata leakage on IntegrityError recovery.

### Current (migration 002)

| Constraint / index | Type | Purpose |
|--------------------|------|---------|
| `uq_document_tenant_app_idempotency` | UNIQUE `(tenant_id, application_id, idempotency_key)` | Request idempotency |
| `ix_documents_tenant_sha256` | INDEX `(tenant_id, sha256)` | Antifraud lookup |
| `ix_documents_tenant_app_sha256` | INDEX `(tenant_id, application_id, sha256)` | App-scoped hash lookup |
| `ix_documents_sha256` | INDEX `(sha256)` | retained from 001 |

**MySQL note:** a UNIQUE index allows multiple `NULL` `idempotency_key` values, so
uploads without a key remain independent rows.

## Migrations

| Revision | Description |
|----------|-------------|
| `001` | Initial schema (do not edit) |
| `002` | Drop tenant SHA uniqueness; add app-scoped idempotency UNIQUE |

### Upgrade safety

Before creating `uq_document_tenant_app_idempotency`, migration `002` scans for
duplicate `(tenant_id, application_id, idempotency_key)` rows where the key is
NOT NULL. If any exist, the migration **aborts with a diagnostic** and does not
delete documents.

### Downgrade limitation

Re-adding `uq_document_tenant_sha256` fails if any tenant has multiple documents
with the same SHA-256 (expected after A1). Downgrade aborts with a clear error
listing conflicts; it does not auto-delete rows.

## Related entities

Documents remain linked to `applications`, `analyses`, `processing_jobs`, and
`payments` as in Phase 1. Analyses stay 1:1 with documents; each application’s
document gets its own analysis.
