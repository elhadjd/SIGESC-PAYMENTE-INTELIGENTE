# Relatório de entrega — Sprint A2.5.2

**ZYVO Payment Intelligence (ZPI)**  
**Tema:** Lease Heartbeat, Ownership Fencing & Safe Finalization  
**Branch:** `cursor/zpi-sprint-a2-5-2-worker-ownership-96b7`  
**Base:** `cursor/zpi-sprint-a2-5-atomic-worker-claim-96b7`  
**Data:** 2026-12-01 (America/New_York)

---

## 1. Diagnóstico anterior (A2.5.1)

| Risco | Situação pré-A2.5.2 |
|-------|---------------------|
| Heartbeat | `renew_job_lease` só uma vez antes de `process` |
| OCR > visibility | Lease expirava → segundo worker podia claimar |
| Persistência stale | `process()` commitava `SUCCEEDED` / limpava locks sem CAS de dono |
| Release stale | `release_job_lock` / falhas podiam limpar lock alheio |
| `process` sem claim | Path PENDING/RETRYING permitido |
| Shutdown | Só `_running=False`; sem cancel do heartbeat |

---

## 2. Arquitectura de ownership

**Token de fencing:** coluna `processing_jobs.lease_token` (UUID, nullable).

Cada `try_claim_job` bem-sucedido gera um token novo. Renew, release e finalize CAS exigem:

`id + locked_by + lease_token + status=RUNNING`

Um claim posterior invalida o token anterior. Jobs antigos com `lease_token=NULL` só voltam a ter token no próximo claim.

Contrato Redis **inalterado**. Outbox A2.3 **preservado**.

---

## 3. Heartbeat

`LeaseHeartbeat` (`lease_heartbeat.py`):

- Thread daemon com **`SessionLocal` independente** (sem partilhar Session entre threads)
- Intervalo configurável: `job_lease_heartbeat_seconds` (default 60; deve ser `< job_visibility_timeout_seconds`)
- Chama `renew_job_lease(..., lease_token=…)`
- Falha → `lost` Event; `cancelled` (shutdown) também aborta
- `DocumentProcessor.process(..., lost_check=…)` verifica nos checkpoints (antes/depois OCR, antes de persistir)
- `stop()` em `finally` do worker (sucesso, erro, ownership lost, shutdown)

---

## 4. Fencing

| Operação | Validação |
|----------|-----------|
| Claim | Novo `lease_token` atómico no UPDATE |
| Renew | `locked_by` + `lease_token` + RUNNING |
| Release | Idem — nunca limpa lock alheio |
| Finalize success | `cas_mark_succeeded` |
| Finalize failure | `cas_mark_failure` |

Worker antigo com token expirado: renew/release/CAS → `False` / `OwnershipLostError`.

---

## 5. Persistência transaccional (CAS)

Antes do commit final:

1. Análise / document / payment preparados na mesma Session
2. `cas_mark_succeeded` (UPDATE atómico)
3. Se rowcount ≠ 1 → `rollback` integral + `OwnershipLostError`
4. Senão → `commit` (Analysis + Document + Job na mesma TX)

Falha/retry: `cas_mark_failure` com a mesma guarda. Sem ownership → não altera estado alheio.

---

## 6. Ficheiros e migrations

| Ficheiro | Papel |
|----------|-------|
| `alembic/versions/005_processing_job_lease_token.py` | ADD `lease_token` (nullable); downgrade DROP |
| `app/models/processing_job.py` | Campo ORM |
| `app/config.py` | `job_lease_heartbeat_seconds` |
| `app/services/job_claim.py` | ClaimResult, JobOwnership, CAS, renew/release com token |
| `app/services/lease_heartbeat.py` | **Novo** — heartbeat |
| `app/services/processing.py` | Ownership obrigatório; checkpoints; CAS finalize |
| `app/workers/processor.py` | Heartbeat + shutdown cancel |
| Testes legados | Claim antes de `process` |
| `tests/integration/test_mysql_worker_ownership.py` | **Novo** — 11 cenários MySQL+Redis |
| Este relatório | Documentação |

**Migration 005:** upgrade/downgrade/re-upgrade testados em MySQL 8.4. Default `NULL` compatível com jobs existentes.

---

## 7. Testes reais vs mocks

| Tipo | Conteúdo |
|------|----------|
| **Reais MySQL 8.4 + Redis** | `test_mysql_worker_ownership.py` (11) + suite A2.5 claim (7) |
| OCR longo | `time.sleep` em `ExtractionPipeline.extract` **> visibility**, com heartbeat real |
| Dois workers | threads + sessões MySQL distintas |
| Mocks | fakeredis/SQLite apenas na suite unitária/API geral — **não** substituem estes |

---

## 8. Resultados

| Suite | Resultado |
|-------|-----------|
| Ownership A2.5.2 MySQL+Redis | 11 passed |
| Claim A2.5 MySQL+Redis | 7 passed |
| Suite completa | **109 passed** |
| Ruff / Mypy | pass |
| Alembic 005 ↑↓↑ | pass |

---

## 9. Riscos residuais

| Risco | Nota |
|-------|------|
| Redis `LREM`+`LPUSH` não atómico | Fora de âmbito (A2.5.3) |
| `recover_stale` só no boot | Inalterado nesta sprint |
| Worker full-buffer | Inalterado |
| Heartbeat depende de MySQL disponível | Falha de DB → lost → abort (fail-closed) |

---

## 10. Veredicto: **PASS**

Critérios da sprint cumpridos com validação multi-worker real (OCR > timeout + heartbeat, stale finalize bloqueado, token fencing, `process` sem ownership rejeitado, shutdown seguro).

**Não** declara Sprint A “produção completa” quanto a A2.5.3 (atomic Redis move). A2.5.3 **não** implementada nesta branch.
