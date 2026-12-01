# Security — isolation, idempotency, antifraud (Sprint A1)

## Deduplication policy

| Concern | Policy |
|---------|--------|
| Request retries | Idempotency key scoped to `(tenant, application)` |
| Same file, different apps | Independent document registrations |
| Same file, same tenant | May raise antifraud **indicator** only |
| Consumer visibility | Never expose foreign document/app identifiers |

## Forbidden behaviours (regression targets)

1. Returning another application’s document `id` on SHA collision
2. Returning another application’s status, analysis, or extracted fields
3. Embedding foreign document IDs in fraud alert `evidence` or verification messages
4. Treating documentary `MATCHED` as financial `CONFIRMED`

## Antifraud hash reuse

When content SHA-256 was already seen under another application in the tenant:

- Intake may set internal flag `hash_reused_in_tenant` on the **new** document
- Worker may emit alert `IDENTICAL_FILE_HASH` with evidence limited to a truncated
  hash prefix of **this** document’s content
- No foreign IDs, app names, or statuses are included

## Authentication reminder

- API keys are stored as SHA-256 hashes; full key shown once
- Admin JWT is tenant-scoped
- Document/file/analysis reads enforce tenant + application scope for API keys

## Related audit finding

This document implements the remediation for audit finding **P0 — cross-application
SHA-256 UniqueConstraint leakage** described in `docs/AUDITORIA_FASE2.md`.
