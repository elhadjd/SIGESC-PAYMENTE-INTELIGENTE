# Auditoria A2.4 — Integridade, concorrência e segurança (READ-ONLY)

**ZYVO Payment Intelligence (ZPI)**  
**Tema:** Auditoria integrada da infraestrutura das Sprints A1, A1.1, A2.1, A2.2 e A2.3  
**Tipo:** Auditoria exclusivamente de leitura (sem implementação)  
**Data:** 2026-12-01 (America/New_York)  
**Branch de referência:** `cursor/zpi-sprint-a2-3-outbox-96b7` (código auditado); documento nesta branch `cursor/zpi-sprint-a2-4-audit-96b7`

---

## 1. Veredicto geral: **PARTIAL**

A cadeia A1–A2.3 corrigiu os P0 de isolamento SHA/idempotência, hardening de fingerprint/antifraude, streaming/escrita atómica, reconciliação e outbox MySQL→Redis.

**Não está pronta para produção multi-worker** enquanto o claim de jobs for check-then-act (`if SUCCEEDED` + `locked_by=…`) sem reivindicação atómica MySQL, e enquanto `recover_stale()` reenfileirar mensagens ainda em processamento noutro worker.

Nenhum ficheiro de código foi alterado nesta auditoria. A Sprint B **não** foi iniciada.

---

## 2. Âmbito

Analisado o código actual da stack (não se assumiu que relatórios anteriores reflectem integralmente a implementação):

| Sprint | Tema | Áreas principais |
|--------|------|------------------|
| A1 | Deduplicação e idempotência | `idempotency.py`, `document_service.py`, constraints Document |
| A1.1 | Fingerprint canónico + antifraude | fingerprint JSON, `duplicate_hash_in_tenant` |
| A2.1 | Upload streaming + escrita atómica | `upload_stream.py`, `storage.py` staging/rename/fsync |
| A2.2 | Reconciliação de armazenamento | `storage_reconciler.py`, admin reconcile |
| A2.3 | Transactional Outbox | `outbox.py`, migration 004, `outbox_dispatcher.py` |

**Restrições respeitadas:** sem alterações a código, sem migrations novas, sem operações destrutivas, sem alterações a Redis/MySQL/configuração, sem acesso a produção, sem Sprint B.

---

## 3. Problemas classificados

### P0 — Sem reivindicação atómica do `ProcessingJob`

| Campo | Detalhe |
|-------|---------|
| **Onde** | `app/workers/processor.py` (~98–111); `DocumentProcessor.process` (~93–97) |
| **Cenário** | Outbox republica (ou `recover_stale` reintroduz) 2 mensagens Redis com o mesmo `job_id`. Worker A e B leem `status != SUCCEEDED`, ambos fazem `locked_by=…; commit`, ambos entram em `process()` e passam a `RUNNING`/`PROCESSING`. |
| **Porquê não basta `if SUCCEEDED`** | Janela entre leitura e commit; ambos veem estado pré-sucesso. Verificação simples de status **não** garante concorrência segura. |
| **Impacto** | OCR/análise duplicada; corrida em `Analysis` (`uq_analysis_document` pode falhar sem tratamento dedicado); possível corrupção de estado. |
| **Correção** | `UPDATE processing_jobs SET status='RUNNING', locked_by=?, locked_at=? WHERE id=? AND status IN ('PENDING','RETRYING') AND (locked_at IS NULL OR locked_at < now-lease)` com rowcount=1; senão ack/skip. Idealmente `SELECT … FOR UPDATE SKIP LOCKED`. |

### P0 — `recover_stale()` é inseguro com vários workers

| Campo | Detalhe |
|-------|---------|
| **Onde** | `DocumentQueue.recover_stale` — move **toda** a lista `processing` de volta para a fila no arranque |
| **Cenário** | Worker A processa; Worker B reinicia e chama `recover_stale` → mensagem de A volta à fila → segundo worker processa o mesmo job. |
| **Correção** | Recovery por idade/visibility timeout; ou claim só de mensagens cujo lease Redis/MySQL expirou; nunca drenar `processing` inteira no boot multi-réplica. |

### P1 — Lease do worker não é renovado nem verificado

| Campo | Detalhe |
|-------|---------|
| **Onde** | `locked_at` / `locked_by` gravados uma vez; sem heartbeat; sem expiração usada no claim |
| **Cenário** | Worker lento/OCR longo; outro assume o job “abandonado” (após recovery) enquanto o primeiro continua. |
| **Correção** | Lease com TTL + renew; claim só se lease expirado. |

### P1 — Worker full-buffer + sem limite de concorrência

| Campo | Detalhe |
|-------|---------|
| **Onde** | `DocumentProcessor.process` → `storage.read()` carrega o ficheiro inteiro |
| **Cenário** | N workers × até 15 MB (+ PDF/OCR) → pressão de memória; documento malformado pode falhar/atrasar o loop (há retries com sleep). |
| **Correção** | Streaming/mmap no worker; pool de concorrência; timeouts OCR; limites de pixels (já notado na Fase 2). |

### P1 — Reconciliador: symlinks / follow-links

| Campo | Detalhe |
|-------|---------|
| **Onde** | `StorageReconciler` apaga paths sem `is_symlink()`; `Path.resolve()` segue links |
| **Cenário** | Path sob tenant A que é symlink para ficheiro de B (se gravável) → delete cross-tenant. |
| **Correção** | Recusar symlinks; `lstat`; validar `resolve().is_relative_to(tenant_dir)` antes de apagar. |

### P1 — Outbox `FAILED` sem recuperação automática

| Campo | Detalhe |
|-------|---------|
| **Onde** | `OutboxDispatcher._schedule_retry` → `FAILED` após `max_attempts` |
| **Impacto** | Job MySQL `PENDING` sem mensagem Redis até intervenção. |
| **Correção** | Alerta/métrica + endpoint admin de requeue; dead-letter auditável. |

### P2 — Race na criação de `Analysis`

| Campo | Detalhe |
|-------|---------|
| **Onde** | `processing.py` add Analysis; existe `uq_analysis_document` |
| **Cenário** | Dois processamentos simultâneos → um `IntegrityError` sem catch específico → requeue/ruído. |
| **Correção** | Catch `IntegrityError`, reutilizar analysis existente, não regredir estado. |

### P2 — Downgrades destrutivos / condicionais

| Rev | Risco |
|-----|--------|
| 004↓ | Drop `outbox_events` → perda de eventos pendentes |
| 003↓ | Perde `duplicate_hash_in_tenant` |
| 002↓ | Falha se SHA duplicados no tenant |

### P2 — Lacunas já conhecidas (não bloqueantes A1)

- Decompression bombs / megapixels (Fase 2)
- Finalize→commit crash: órfão até grace+reconcile (mitigado A2.1/A2.2)
- Publish Redis → crash antes de `PUBLISHED`: republicação (mitigado parcialmente por idempotência fraca do worker)

---

## 4. Ficheiros e funções afectados

| Área | Ficheiros / funções |
|------|---------------------|
| Claim / worker | `backend/app/workers/processor.py`; `DocumentProcessor.process` |
| Fila Redis | `DocumentQueue.recover_stale`, BRPOPLPUSH / ack |
| Processamento | `backend/app/services/processing.py` (Analysis, estados) |
| Storage | `backend/app/services/storage.py` (`read`, staging, finalize, cleanup) |
| Upload | `backend/app/services/upload_stream.py`; `document_service.accept_upload` |
| Reconcile | `backend/app/services/storage_reconciler.py`; admin storage endpoints |
| Outbox | `backend/app/models/outbox.py`; `outbox_dispatcher.py`; migration 004 |
| Idempotência | `backend/app/services/idempotency.py`; constraints Document |
| Migrations | `001`–`004` Alembic |

---

## 5. Por área (detalhe)

### 5.1 Idempotência e isolamento (A1, A1.1) — **PASS com ressalvas**

Verificado:

- Fingerprint canónico e normalização JSON — OK
- Escopo `(tenant_id, application_id, idempotency_key)` UNIQUE — OK
- Uploads simultâneos — cobertos por testes MySQL de concorrência
- Mesmo conteúdo, aplicações diferentes — docs independentes
- Mesma key, conteúdo diferente — rejeição/conflito conforme desenho
- Sem divulgação de metadados entre aplicações — OK após fix P0 cross-app SHA
- `duplicate_hash_in_tenant` persistido em coluna dedicada — OK
- Integridade migrations 001, 002, 003 na sequência actual (+004) — OK

### 5.2 Upload e armazenamento (A2.1) — **PASS / PARTIAL**

Verificado:

- Streaming e hard cap — OK
- Escrita temporária e rename atómico (`os.replace`) — OK
- fsync do ficheiro e persistência do directório (quando suportada) — OK
- Limpeza em falhas e cancelamentos — OK
- Segurança de `STORAGE_ROOT` / path traversal em `read()` via `is_relative_to` — OK
- Proteção explícita contra symlinks — fraca (PARTIAL)
- Falhas de disco — parcial (cleanup best-effort; sem testes ENOSPC ponta a ponta)
- Compatibilidade storage ↔ documentos ↔ worker — layout alinhado; worker ainda full-buffer

### 5.3 Reconciliador (A2.2) — **PASS / PARTIAL**

Verificado:

- Isolamento por tenant — OK (`ctx.tenant_id`)
- Validação de paths antes de apagar — parcial (sem deny de symlink)
- Endpoint administrativo com JWT — OK
- Leases / locks / dry-run default — OK
- Concorrência upload ∥ reconcile — risco residual; testes em falta
- Falhas MySQL → não apagar — OK
- Impossibilidade de apagar documentos válidos por erro de classificação — mitigado por lookups `(id, tenant_id)` e dry-run; residual symlink P1

### 5.4 Transactional Outbox (A2.3) — **PASS / PARTIAL**

Verificado:

- Documento + ProcessingJob + OutboxEvent na mesma transação — OK
- Dispatcher com aquisição atómica de leases (`SKIP LOCKED`) — OK
- Expiração e recuperação de leases — OK no dispatcher
- Publicação duplicada possível (crash após LPUSH antes de `PUBLISHED`) — esperado; depende do worker
- Retry e backoff — OK até `max_attempts` → `FAILED`
- Tratamento de `FAILED` — sem requeue automático (P1)
- Recuperação após reinício do dispatcher — OK (PENDING/reclaim)
- Ausência de perda de eventos — OK enquanto PENDING/PUBLISHING; risco operacional em `FAILED`

### 5.5 Concorrência dos workers — **FAIL para multi-worker** (prioridade especial)

| # | Cenário | Estado actual |
|---|---------|----------------|
| 1 | Dois workers recebem simultaneamente a mesma mensagem Redis | BRPOPLPUSH entrega a um só — **OK** |
| 2 | Dois workers tentam processar o mesmo `document_id` (duas msgs) | **Não seguro** — sem CAS |
| 3 | Worker morre depois de mudar o job para PROCESSING | Recovery via lista Redis / requeue; pode duplicar |
| 4 | Lease expira enquanto ainda processa | **Não há lease efectivo** |
| 5 | Mensagem antiga chega após documento COMPLETED | Skip parcial se analysis existe |
| 6 | Documento FAILED recebe mensagem duplicada | Skip se terminal+analysis; senão risco |
| 7 | Duas analyses tentam persistir em simultâneo | Constraint UNIQUE; falta catch limpo |
| 8 | Analysis existente reutilizada sem regressão de estado | Implementado para COMPLETED/MANUAL_REVIEW |

**Confirmação pedida:** **não** existe reivindicação atómica do job no MySQL. A protecção actual é insuficiente para dois processamentos simultâneos.

### 5.6 Worker e consumo de memória — **PARTIAL / FAIL sob carga**

| Pergunta | Resposta |
|----------|----------|
| Continua a usar `storage.read()` full-buffer? | **Sim** |
| Impacto com vários documentos simultâneos? | N × até ~15 MB + PDF/OCR em RAM |
| Limites de concorrência? | Não (além do número de processos worker) |
| Timeouts? | Retries com sleep; sem timeout OCR dedicado claro |
| Recursos OCR/PDF libertados? | Depende do caminho de erro; sem garantia auditada |
| Documento malformado pode bloquear o worker? | Pode atrasar o loop; risco residual |
| Jobs PROCESSING abandonados? | Via `recover_stale` (inseguro multi-worker) |

### 5.7 Migrations e compatibilidade (001–004) — **PARTIAL**

| Aspecto | Avaliação |
|---------|-----------|
| Upgrade completo 001→004 | Sequência coerente |
| Downgrade | 004 e 003 destrutivos; 002 pode falhar com dados duplicados |
| Upgrade novamente | Possível se downgrade limpo; 002↓ pode bloquear |
| Preservação de dados | Upgrade preserva; downgrade 004 perde outbox |
| Índices e constraints | UNIQUE app-scoped + analysis document + outbox |
| MySQL 8.4 | Testes de integração presentes para subset crítico |
| Jobs existentes | Compatíveis no upgrade; outbox novo não reescreve histórico Redis |

---

## 6. Cenários de falha reproduzíveis

1. **Dois workers + republicação outbox:** forçar `PUBLISHED` falho após LPUSH; dois consumidores BRPOPLPUSH em mensagens distintas com o mesmo `job_id` → ambos processam.
2. **Boot de segundo worker:** Worker A em OCR; Worker B chama `recover_stale` → requeue da mensagem de A → processamento paralelo.
3. **Lease “fantasma”:** marcar `locked_at` antigo / recovery agressivo enquanto OCR corre → segundo claim sem heartbeat.
4. **Corrida Analysis:** dois `process()` no mesmo `document_id` → um `IntegrityError` em `uq_analysis_document`.
5. **Symlink no reconcile (se plantável):** ficheiro sob tenant A linkado a path de B → delete com `execute=true`.
6. **Outbox FAILED:** esgotar `max_attempts` com Redis down prolongado → job PENDING sem mensagem até ops.

---

## 7. Testes existentes e lacunas

### Existem (úteis)

- Fingerprint canónico / normalização
- Dedup e isolamento multi-app
- MySQL concurrency de idempotency keys
- Streaming / oversize hard cap
- Reconciler dry-run e isolamento de tenant (parcial)
- Outbox mesma TX / Redis down / dispatcher lease (parcial)
- Skip se job já SUCCEEDED / documento COMPLETED (cenário feliz, não duel)

### Lacunas críticas (integração real MySQL 8.4 + Redis, multi-process)

1. Dois workers no mesmo job
2. `recover_stale` com worker ainda activo
3. Lease expirado durante OCR
4. Crash do dispatcher entre LPUSH e `PUBLISHED`
5. Crash do worker em PROCESSING
6. Corrida `IntegrityError` na Analysis
7. Reconciliação concorrente com upload
8. Path traversal / symlink destrutivo
9. Falhas de filesystem (ENOSPC) ponta a ponta
10. Restart completo da stack (api + worker + redis + mysql)

**Nota:** muitos testes usam SQLite/fakeredis. MySQL 8.4 cobre constraints/outbox/reconcile, **não** o duelo de workers.

---

## 8. Recomendações de correcção (ordem)

1. **Claim atómico MySQL** do job (+ testes com 2 workers)
2. **Corrigir `recover_stale`** (visibility/lease; não drain global)
3. Heartbeat/lease de worker + skip se lock alheio fresco
4. Catch `IntegrityError` na criação de Analysis e reutilizar sem regressão
5. Deny de symlinks no storage/reconciler
6. Streaming / limites de memória e timeouts no worker
7. Ops/métricas/endpoint para outbox `FAILED`

---

## 9. Riscos residuais

- Multi-réplica worker hoje é **unsafe by default**
- Memória do worker sob carga (full-buffer)
- Eventos outbox `FAILED` silenciosos
- Downgrade 004 perde intent de publicação
- Symlinks no reconcile sem hardening completo
- Lacunas de testes de concorrência real multi-process

---

## 10. Parecer — prontidão técnica da Sprint A

| Critério | Parecer |
|----------|---------|
| Isolamento multi-app / idempotência | Pronto para merge com confiança alta |
| Upload streaming + atómico | Pronto |
| Reconcile + outbox (single worker) | Aceitável em staging |
| Produção multi-worker / HA | **Não** — exige hardening de concorrência pós-A2.4 |

**Sprint A não deve ser declarada “concluída para produção”** até mitigar os P0 de concorrência do worker.

---

## 11. Encerramento

- Relatório apenas documental; **sem implementação**
- Aguarda revisão e aprovação antes de qualquer correcção
- Sprint B **não** iniciada
