# Relatório de entrega — Sprint A2.5

**ZYVO Payment Intelligence (ZPI)**  
**Tema:** Atomic Worker Claim & Safe Queue Recovery  
**Branch:** `cursor/zpi-sprint-a2-5-atomic-worker-claim-96b7`  
**Base (stack):** `cursor/zpi-sprint-a2-4-audit-96b7` → `cursor/zpi-sprint-a2-3-outbox-96b7`  
**Data:** 2026-12-01 (America/New_York)

---

## 1. Diagnóstico do comportamento anterior

| Componente | Comportamento anterior (P0 A2.4) |
|------------|----------------------------------|
| Worker claim | `job.locked_by = …; commit` sem `UPDATE … WHERE` — check-then-act |
| `DocumentProcessor.process` | `if status != SUCCEEDED` depois `status = RUNNING` — janela de corrida |
| `DocumentQueue.recover_stale` | `RPOPLPUSH` de **toda** a lista `processing` no boot |
| Multi-worker | Segundo worker no arranque reintroduzia mensagens de workers activos |
| Outbox at-least-once | Republicação Redis correcta; worker sem CAS → OCR/análise duplicáveis |

---

## 2. Ficheiros alterados

| Ficheiro | Papel |
|----------|-------|
| `backend/app/services/job_claim.py` | **Novo** — `try_claim_job`, `renew_job_lease`, `release_job_lock`, `classify_processing_message` |
| `backend/app/workers/processor.py` | Claim atómico antes de OCR; recover com classificador MySQL; ACK seguro em contention |
| `backend/app/services/queue.py` | `recover_stale(decide=…)` — sem drain global; default seguro = no-op |
| `backend/app/services/processing.py` | Respeita claim RUNNING (sem re-bump de attempt); limpa locks; `IntegrityError` em Analysis |
| `backend/tests/integration/test_mysql_worker_claim.py` | **Novo** — 7 testes MySQL 8.4 + Redis reais |
| `docs/RELATORIO_SPRINT_A2_5.md` | Este relatório |

**Migrations:** nenhuma. `locked_by` / `locked_at` e `job_visibility_timeout_seconds` já existiam.  
**Contrato Redis:** inalterado (`message_id`, `job_id`, `document_id`, `tenant_id`, `attempt`).

---

## 3. Novo mecanismo de claim

Estratégia escolhida: **um único `UPDATE … WHERE` com verificação de `rowcount`** (não `SELECT FOR UPDATE SKIP LOCKED` em paralelo).

Razão: o worker já conhece o `job_id` da mensagem Redis; o compare-and-set no MySQL é a forma mais simples e segura de garantir um único dono, alinhada ao requisito de rowcount.

Condições de aquisição:

- `PENDING` / `RETRYING` com `locked_at` nulo ou **expirado** (`now - job_visibility_timeout_seconds`)
- **ou** `RUNNING` com lease expirado (worker abandonado)

Efeitos atómicos:

- `status → RUNNING`
- `locked_by` / `locked_at` do worker
- `attempt += 1` só se o estado anterior era `PENDING`/`RETRYING` (ordem SET no MySQL: attempt **antes** de status)
- Mensagem sem claim → **ACK** (não rouba lock activo; não deixa entry presa em `processing`)

Estados terminais (`SUCCEEDED`, `DEAD`) → ACK/skip sem OCR.

---

## 4. Novo mecanismo de recuperação

`recover_stale(decide=…)`:

1. **Não** drena a lista `processing` sem classificador.
2. Sem `decide` → return `0` (default multi-worker seguro).
3. Com `decide` (worker usa `classify_processing_message` via MySQL):
   - `leave` — lease fresco → não tocar
   - `requeue` — lease expirado / unlocked → `LREM` + `LPUSH` só se `LREM` removeu
   - `discard` — job terminal/ausente → ACK sem requeue
4. Falha MySQL no classificador → `leave` (fail-closed).

Autoridade de ownership: **MySQL**. Redis continua at-least-once; claim CAS impede execução simultânea após redelivery.

---

## 5. Testes executados e resultados

| Suite | Resultado |
|-------|-----------|
| `tests/integration/test_mysql_worker_claim.py` (MySQL 8.4 + Redis) | **7 passed** |
| Suite completa `pytest` | **98 passed** |
| Ruff | pass |
| Mypy (`app`) | pass |

### Testes reais (obrigatórios) vs mocks

| Teste | Tipo | Resultado |
|-------|------|-----------|
| 1. Dois workers, mesmo job | MySQL real + threads | PASS — 1 claim |
| 2. Mensagem Redis duplicada | MySQL + Redis reais | PASS — 1 process |
| 3. Reinício B com A activo | MySQL + Redis reais | PASS — recover=0; B não claim |
| 4. Worker interrompido + expiry | MySQL + Redis reais | PASS — requeue + reclaim B |
| 5. Job concluído | MySQL + Redis reais | PASS — sem OCR/regressão |
| 6. Concorrência repetida (3 ciclos × 4) | MySQL real | PASS — 1 winner/ciclo |
| Extra: recover sem `decide` | Redis real | PASS — noop |

SQLite/fakeredis **não** substituem estes testes.

---

## 6. Migrations

Nenhuma. Impacto em dados existentes: nulo. Jobs já `RUNNING` sem lease fresco tornam-se recuperáveis após `job_visibility_timeout_seconds` (default 300s).

---

## 7. Riscos residuais

| Risco | Severidade | Nota |
|-------|------------|------|
| OCR mais longo que `job_visibility_timeout_seconds` sem heartbeat contínuo | P1 | Há `renew_job_lease` no início; renovação mid-OCR ainda limitada |
| Worker full-buffer (`storage.read`) | P1 | Fora do âmbito A2.5 (A2.4) |
| Outbox `FAILED` sem requeue automático | P1 | Inalterado |
| Symlinks no reconciler | P1 | Inalterado |
| Dois processos a chamar `DocumentProcessor.process` **sem** claim | P2 | Caminho legacy para testes; workers de produção claimam sempre |

---

## 8. Veredicto final: **PASS**

Os dois bloqueadores P0 da auditoria A2.4 estão corrigidos e cobertos por testes de integração **reais** MySQL 8.4 + Redis:

- Dois workers **não** executam o mesmo job em simultâneo.
- Nenhum worker recupera o trabalho de outro com lease activo.
- Jobs abandonados são recuperáveis após expiração.
- Mensagens duplicadas / jobs concluídos não regridem nem duplicam análise.
- Outbox A2.3 preservado (at-least-once + contrato Redis).

**Nota:** isto **não** declara por si só a Sprint A “concluída para produção” em todos os eixos da A2.4 (memória do worker, symlinks, outbox FAILED). Declara apenas que os P0 de claim/recovery multi-worker estão resolvidos com validação multi-worker real.
