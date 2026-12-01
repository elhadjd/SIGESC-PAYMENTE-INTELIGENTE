# Relatório de entrega — Sprint A2.5.3

**ZYVO Payment Intelligence (ZPI)**  
**Tema:** Redis Atomic Recovery, Periodic Recovery e Queue Reconciliation  
**Branch:** `cursor/zpi-sprint-a2-5-3-atomic-redis-recovery-96b7`  
**Base:** `cursor/zpi-sprint-a2-5-2-worker-ownership-96b7`  
**Data:** 2026-12-01 (America/New_York)

---

## 1. Branch e commit

- Branch: `cursor/zpi-sprint-a2-5-3-atomic-redis-recovery-96b7`
- Commit de referência: `544ee67f6ec405d25d1222d83f0780db33fd7c95`

---

## 2. Ficheiros criados e modificados

| Ficheiro | Papel |
|----------|-------|
| `backend/app/services/queue.py` | Lua `LREM+LPUSH` atómico; requeue Lua; locks NX; `list_job_ids` |
| `backend/app/services/queue_reconciler.py` | **Novo** — MySQL→Redis reconcile |
| `backend/app/workers/processor.py` | Recover periódico + reconcile tick |
| `backend/app/config.py` | `job_recover_interval_seconds`, `job_reconcile_*` |
| `backend/tests/integration/test_mysql_redis_recovery.py` | **Novo** — 14 testes Redis+MySQL reais |
| `docs/RELATORIO_SPRINT_A2_5_3.md` | Este relatório |

**Migrations:** nenhuma (A2.5.2 `lease_token` preservado).

---

## 3. Atomicidade Redis

Scripts Lua registados em `DocumentQueue`:

1. **Atomic move** — `LREM` source (count=1) + `LPUSH` dest do **mesmo** payload; retorna 0 se já não estava em source.  
2. **Atomic requeue** — `LREM` old + `LPUSH` new (attempt+1).  
3. **Lock release** — compare-and-del do owner.

`recover_stale` usa o move Lua para `requeue`; `discard`/`ack` continuam `LREM` simples (já atómico).  
Contrato da mensagem Redis **inalterado** (`message_id`, `job_id`, `document_id`, `tenant_id`, `attempt`).

Não existe janela de processo entre remoção e reintrodução — o motor Redis executa o script como unidade.

---

## 4. Recuperação periódica

- Settings: `job_recover_interval_seconds` (default 30).  
- Worker: além do boot, chama `_run_recover` no loop (junto com outbox tick).  
- Lock Redis NX `queue:recover_lock` evita recuperações concorrentes desnecessárias entre workers.  
- Classificação MySQL via `classify_processing_message` (respeita `locked_by` / `locked_at` / lease).  
- Falha MySQL → `leave` (fail-closed). Falha Redis → return 0, sem mutar MySQL.

---

## 5. Reconciliação MySQL → Redis

`QueueReconciler.reconcile_batch`:

1. Ping Redis; se down → abort (não destrutivo).  
2. Lock NX `queue:reconcile_lock`.  
3. Candidatos: `PENDING`/`RETRYING`; `RUNNING` só com lease expirado / `locked_at` nulo.  
4. Snapshot de `job_id` em fila + processing.  
5. Skip se presente, se lease fresco, se terminal.  
6. Republica com `message_id` estável (`queue_message_id` ou outbox id — **mesmo se PUBLISHED**).  
7. Não assume que Outbox `PUBLISHED` ⇒ mensagem ainda no Redis.

Compatível com claim/`lease_token`/heartbeat A2.5.2: republicação at-least-once; claim CAS impede OCR duplo.

---

## 6–7. Testes e concorrência real

| Suite | Resultado |
|-------|-----------|
| `test_mysql_redis_recovery.py` (Redis+MySQL reais) | **14 passed** |
| Claim A2.5 + Ownership A2.5.2 | verdes |
| Suite completa | **123 passed** |
| Ruff / Mypy | pass |

Cenários cobertos (reais): Lua move/requeue; dois recovers; duplicados; Redis down fail-closed; “flush” + republish apesar de outbox PUBLISHED; lease activo; lease expirado; job sem mensagem; skip se presente; MySQL error; terminais; outbox+claim; lock stampede.

---

## 8. Migrations

Nenhuma nesta sprint.

---

## 9. Limitações / riscos residuais

| Risco | Nota |
|-------|------|
| `list_job_ids` faz `LRANGE` completo | Adequado a volumes moderados; filas enormes podem precisar índice auxiliar |
| ACK por `json.dumps(payload)` | Continua sensível a igualdade exacta da string (pré-existente) |
| Reconcile republica at-least-once | Mitigado por claim fencing A2.5.2 |
| Worker full-buffer / OCR memória | Fora de âmbito |

`financial_verification_status=CONFIRMED` **não** é alterado por OCR/antifraud (inalterado).

---

## 10. Veredicto: **PASS**

Transições críticas Redis são atómicas (Lua); recover é periódico e multi-worker seguro; reconcile cobre jobs recuperáveis sem mensagem Redis sem duplicação descontrolada; testes Redis+MySQL reais passam; sem regressão A1–A2.5.2 na suite.

**Não** autoriza declaração de prontidão total de produção do ZPI nem merge/deploy.
