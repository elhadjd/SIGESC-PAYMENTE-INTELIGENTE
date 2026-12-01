# Relatório de entrega — Sprint A2.3

**ZYVO Payment Intelligence (ZPI)**  
**Tema:** Transactional Outbox e consistência MySQL ↔ Redis  
**Branch:** `cursor/zpi-sprint-a2-3-outbox-96b7`  
**Base:** `cursor/zpi-sprint-a2-2-reconciler-96b7`  
**Data:** 2026-12-01 (America/New_York)

---

## Auditoria inicial

| Ponto | Comportamento anterior |
|-------|------------------------|
| `accept_upload` | `flush` → `queue.enqueue` (Redis) → `commit` MySQL |
| Falha Redis após flush | Rollback (A1) ou inconsistência se ordem inversa |
| Falha commit após enqueue | Mensagem Redis órfã |
| Worker | `recover_stale` + skip se `job.status == SUCCEEDED` |
| Analysis | `UniqueConstraint(document_id)` |

---

## Arquitectura Outbox

1. **Mesma TX MySQL:** `Document` + `ProcessingJob` + `OutboxEvent` → `commit`.  
2. **Sem Redis dentro da TX.**  
3. Após commit: publish best-effort imediato; se falhar, evento fica `PENDING`.  
4. **Dispatcher** (`OutboxDispatcher`) reivindica eventos com lease + `FOR UPDATE SKIP LOCKED` (MySQL 8), publica no Redis **com o mesmo contrato** (`message_id`, `job_id`, `document_id`, `tenant_id`, `attempt`), só depois marca `PUBLISHED`.  
5. `message_id` estável = `outbox_events.id`.  
6. Worker ticka o dispatcher entre `dequeue`s (sem processo Compose extra).  
7. `recover_stale` Redis mantido.

---

## Migration

`004_outbox_events.py` — tabela `outbox_events` + índices.  
**Não** edita `001`–`003`. Downgrade remove a tabela.

---

## Retry e leases

- Estados: `PENDING` → `PUBLISHING` → `PUBLISHED` | `FAILED`  
- Lease: `lease_owner` + `lease_expires_at` (default 30s)  
- Backoff exponencial (`outbox_backoff_base_seconds` … `max`)  
- Lease expirado → outro dispatcher pode recuperar  
- Evento com falha não bloqueia os seguintes (batch ordenado por `created_at`)

---

## Anti-duplicação

- Redis pode receber o mesmo evento mais de uma vez.  
- Worker: skip se `job.status == SUCCEEDED`.  
- `DocumentProcessor`: não regride `COMPLETED` / `MANUAL_REVIEW` / `FAILED`; reutiliza analysis existente.  
- DB: `uq_analysis_document` impede duas analyses.

---

## Compatibilidade

- Mesma fila Redis `zpi:document_jobs`.  
- Jobs já em processing list recuperáveis via `recover_stale`.  
- Uploads novos deixam de depender de Redis para o commit.

---

## Testes

| Verificação | Resultado |
|-------------|-----------|
| pytest | **91 passed** |
| Ruff / Mypy | OK |
| Alembic 004 up/down/up | OK |
| MySQL outbox + concurrency | OK |

---

## Limitações

- Publish imediato pós-commit ainda é best-effort (dispatcher recupera).  
- SQLite nos unit tests não tem `SKIP LOCKED` (fallback sem skip).  
- Eventos `FAILED` após max attempts exigem intervenção operacional.  
- Sem UI admin para outbox nesta sprint.

---

## Confirmações

- Produção não alterada.  
- Migrations `001`–`003` intactas.  
- Fingerprint/idempotência A1/A1.1 e reconciler A2.2 preservados.  
- Sprint A2 **não** declarada concluída — apenas **A2.3**.
