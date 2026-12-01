# Auditoria A2.5.4 — Integridade, concorrência e recuperação (READ-ONLY)

**ZYVO Payment Intelligence (ZPI)**  
**Tema:** Auditoria integrada dos Sprints A1, A1.1, A2.1, A2.2, A2.3, A2.5, A2.5.2 e A2.5.3  
**Tipo:** Auditoria exclusivamente de leitura (sem implementação)  
**Data:** 2026-12-01 (America/New_York)  
**Branch de referência:** `cursor/zpi-sprint-a2-5-3-atomic-redis-recovery-96b7`  
**Commit de referência:** `544ee67f6ec405d25d1222d83f0780db33fd7c95` (código); HEAD documental pode incluir commits só de docs sobre essa base  

---

## 1. Veredicto geral: **PARTIAL**

A cadeia A1→A2.5.3 está **tecnicamente coerente** para multi-worker no caminho feliz e nos P0 históricos (claim, lease fencing, LREM+LPUSH, recover periódico, reconcile MySQL→Redis). A suite local passou (**123 passed**).

**Não** está pronta para declaração de produção: permanecem **P1** em symlinks do storage/reconciler, decompression bombs, OCR sem timeout (lease sticky) e Redis sem AUTH no compose.

Nenhum ficheiro de código foi alterado nesta auditoria. A Sprint B **não** foi iniciada.

---

## 2. Resumo executivo

| Domínio | Estado |
|---------|--------|
| Idempotência / isolamento multi-app | Sólido |
| Streaming + escrita atómica | Sólido (órfãos pré-commit mitigados por reconciler) |
| Outbox mesma TX + at-least-once | Sólido; `PUBLISHED` ≠ presença Redis (mitigado A2.5.3) |
| Claim + `lease_token` + heartbeat + CAS | Sólido para P0 A2.5.1 |
| Redis Lua recover/requeue | Sólido |
| Integridade financeira (`CONFIRMED`) | OCR/IA **não** confirmam |
| Storage symlink / image DoS / hang OCR | Lacunas P1 |

---

## 3. Estado por sprint

| Sprint | Parecer |
|--------|---------|
| A1 / A1.1 | **PASS** — UNIQUE app-scoped; fingerprint; `duplicate_hash_in_tenant` |
| A2.1 | **PASS** — streaming, hard cap, staging/`os.replace`/fsync |
| A2.2 | **PARTIAL** — dry-run, tenant, DB-fail-closed OK; **symlinks** e TOCTOU residual |
| A2.3 | **PASS/PARTIAL** — mesma TX; leases; FAILED depende do reconciler |
| A2.5 | **PASS** — claim CAS; recover classificado |
| A2.5.2 | **PASS** — token, heartbeat, finalize CAS; `process` exige ownership |
| A2.5.3 | **PASS** — Lua atómico; recover periódico; QueueReconciler |

---

## 4. Achados classificados

### P0

**Nenhum** no código actual da cadeia claim/Redis/outbox/financeira.

---

### P1

#### P1-1 — Symlinks no storage/reconciler

| Campo | Detalhe |
|-------|---------|
| **Onde** | `backend/app/services/storage_reconciler.py` (`_reconcile_document_dir`, walks ~377–553); `backend/app/services/storage.py` sem `is_symlink`/`lstat` |
| **Cenário** | Directory symlink sob tenant A → ficheiros de B; `execute=true` apaga o alvo |
| **Impacto** | Delete cross-tenant de docs válidos se o FS permitir criar symlinks |

#### P1-2 — Decompression bomb (imagens)

| Campo | Detalhe |
|-------|---------|
| **Onde** | `backend/app/services/file_validation.py` `_validate_image_path` / `_validate_image_bytes` (~118–145) — `img.load()` sem `Image.MAX_IMAGE_PIXELS`; também `image_prep.py`, antifraud phash |
| **Cenário** | Imagem pequena comprimida ≤15 MB expande para gigapixels |
| **Impacto** | OOM API/worker |

#### P1-3 — OCR/processo hung + heartbeat = lease eterno

| Campo | Detalhe |
|-------|---------|
| **Onde** | `backend/app/services/processing.py` ~139 (`extract`); `backend/app/services/lease_heartbeat.py` renova enquanto bloqueado; classify/`QueueReconciler` **não** roubam lease fresco |
| **Cenário** | OCR/Tesseract bloqueado indefinidamente |
| **Impacto** | Worker e job presos até intervenção; recover periódico não ajuda |

#### P1-4 — Redis sem AUTH + porta publicada

| Campo | Detalhe |
|-------|---------|
| **Onde** | `docker-compose.yml` serviço redis (~33–38) |
| **Impacto** | Rede alcançável ⇒ forge/drain da fila |

#### P1-5 — Worker `storage.read()` full-buffer

| Campo | Detalhe |
|-------|---------|
| **Onde** | `backend/app/services/storage.py` `read` ~228–239; `backend/app/services/processing.py` ~137 |
| **Impacto** | N workers × ficheiro + OCR/PDF raster → pressão de RAM (mitigado por 1 job/processo) |

---

### P2

#### P2-1 — Crash finalize→commit MySQL

| Campo | Detalhe |
|-------|---------|
| **Onde** | `document_service.accept_upload` (~147–242) |
| **Impacto** | Órfão em disco até grace+reconcile |

#### P2-2 — `cleanup_path` sem `is_relative_to`

| Campo | Detalhe |
|-------|---------|
| **Onde** | `storage.py` ~244–262 |
| **Impacto** | Unlink sem containment explícito sob `STORAGE_ROOT` |

#### P2-3 — TOCTOU reconciler lookup→delete

| Campo | Detalhe |
|-------|---------|
| **Onde** | `storage_reconciler._reconcile_document_dir` (~456–553) |
| **Impacto** | Sem re-lookup imediato pré-unlink; grace default 3600s reduz risco |

#### P2-4 — `read()` só confina a `STORAGE_ROOT`, não ao tenant

| Campo | Detalhe |
|-------|---------|
| **Onde** | `storage.py` ~228–239; download `documents.py` ~230–243 |
| **Impacto** | Path intra-root cross-tenant se `stored_path` na DB estiver comprometido |

#### P2-5 — Outbox LPUSH→`PUBLISHED` / `FAILED` sticky

| Campo | Detalhe |
|-------|---------|
| **Onde** | `outbox_dispatcher._publish_one` ~195–209; `_schedule_retry` → FAILED |
| **Impacto** | Duplicados Redis / eventos FAILED; mitigado por claim + `QueueReconciler` |

#### P2-6 — Exception no worker: release lock → ACK sem requeue

| Campo | Detalhe |
|-------|---------|
| **Onde** | `processor.py` ~296–309 |
| **Impacto** | Se status continua `RUNNING` após `release_job_lock`, faz ACK; job fica `RUNNING` unlocked até reconcile (`running_unlocked` em `queue_reconciler.py` ~193–203) |

#### P2-7 — ACK/`requeue` por string JSON exacta

| Campo | Detalhe |
|-------|---------|
| **Onde** | `queue.py` `ack`/`requeue` ~123–140 |
| **Impacto** | `LREM` sensível a serialização do payload |

#### P2-8 — Lock reconcile NX pode expirar mid-batch

| Campo | Detalhe |
|-------|---------|
| **Onde** | `job_reconcile_lock_seconds=55`; sem refresh em `reconcile_batch` |
| **Impacto** | Possível dupla republicação (fenced pelo claim) |

#### P2-9 — Shutdown não liberta lease

| Campo | Detalhe |
|-------|---------|
| **Onde** | `OwnershipLostError` / cancel → ACK sem release (`processor.py` ~280–283) |
| **Impacto** | Espera visibility timeout |

#### P2-10 — Rate limit

| Campo | Detalhe |
|-------|---------|
| **Onde** | `upload_rate_limit_per_minute` não usado; limiter in-memory por IP (`main.py` ~31–51) |
| **Impacto** | Limite de upload dedicado ineficaz; bypass multi-IP / multi-réplica |

#### P2-11 — `SECRET_KEY` default não bloqueado em production

| Campo | Detalhe |
|-------|---------|
| **Onde** | `config.py` ~25 |
| **Impacto** | Foot-gun operacional |

#### P2-12 — Download carrega ficheiro inteiro antes de `FileResponse`

| Campo | Detalhe |
|-------|---------|
| **Onde** | `documents.py` ~230–243 |
| **Impacto** | Pico de RAM desnecessário em downloads autenticados |

---

### P3

- Race intake `duplicate_hash_in_tenant` (re-detect no worker)
- Outbox `_try_claim_single` sem `SKIP LOCKED`
- `list_job_ids` LRANGE completo
- Enum `CONFIRMED` sem serviço de confirmação autorizado (seguro hoje; frágil amanhã)
- `confirmation_source` nunca escrito
- Bootstrap token com `!=` em vez de `compare_digest`
- Sleep bloqueante no retry do worker

---

## 5. Por área (confirmações pedidas)

### Upload / idempotência — **PASS**

UNIQUE `(tenant, app, key)`; fingerprint canónico; conflito 409; streaming+cap; staging atómico. Crash pré-commit = órfão esperado (P2-1).

### Storage / reconciler — **PARTIAL**

Admin JWT + tenant scope + dry-run + DB fail-closed + row válida preservada: **OK**. Symlink (P1-1) e TOCTOU (P2-3): **não OK** para produção endurecida.

### Outbox — **PASS com ressalvas**

Doc+Job+Outbox mesma TX; publish pós-commit; leases. `PUBLISHED` **não** prova presença Redis — reconcile A2.5.3 correcto. FAILED depende do reconciler.

### Ownership — **PASS**

Claim atómico; novo `lease_token`; renew/release/CAS fenced; heartbeat; `process` exige ownership; stale owner não finaliza. Residuais P2-6/P2-9/P1-3.

### Redis — **PASS com ressalvas**

Lua move/requeue fecha perda LREM+LPUSH. Recover periódico + classify. Reconcile seguro para leases activos/terminais. Residuais P2-7/P2-8.

### Financeiro — **PASS (estado actual)**

`VerificationEngine` força `financial_verification_status=PENDING` (`verification/engine.py` ~132–136); Payment criado `PENDING`; OCR/antifraud não escrevem `CONFIRMED`. Sem endpoint de confirmação.

### Segurança / isolamento — **PARTIAL**

Isolamento tenant/app e download autenticado OK. P1 bombs + Redis AUTH + rate-limit/prod secret.

### Worker memória — **PARTIAL**

1 job/processo; full-buffer + sem timeout OCR = P1/P2.

---

## 6. Testes executados e resultados

```text
cd backend && python -m pytest -q
→ 123 passed
```

Cobertura real MySQL+Redis: claim, ownership/heartbeat, Lua recover, reconcile.

**Lacunas:** symlink destrutivo; bomb de pixels; hang OCR/timeout; TOCTOU reconcile storage; crash kill entre finalize e commit; Redis AUTH; multi-API rate-limit.

Mocks (SQLite/fakeredis) cobrem API unitária — **não** substituem as suites `test_mysql_*`.

---

## 7. Riscos ainda abertos

1. Symlink → delete cross-tenant
2. DoS por imagem/OCR memória
3. Worker hung com lease renovado
4. Redis sem autenticação no compose
5. Dependência operacional do reconcile para alguns caminhos de ACK

---

## 8. Correcções recomendadas (prioridade)

1. **P1** Deny symlinks (`lstat`/`is_symlink`) em storage + reconciler; re-lookup DB imediato pré-delete
2. **P1** `Image.MAX_IMAGE_PIXELS` + limites de decode; timeout OCR cancelável
3. **P1** Redis `requirepass` / rede privada; recusar `SECRET_KEY` default em production
4. **P2** Streaming/mmap no worker; ACK/requeue por raw Redis ou message_id estável
5. **P2** Corrigir handler de excepções do worker (RUNNING unlocked → requeue/reconcile explícito)
6. **P2** Refresh do lock de reconcile; rate limit por API key
7. **P3** Serviço auditável de confirmação financeira (quando Sprint B/financeiro)

---

## 9. Critérios para arquitectura “tecnicamente estável”

- [x] Claim/fencing multi-worker com testes reais
- [x] Redis recover atómico + periódico + reconcile
- [x] Outbox TX + at-least-once fenced
- [x] Financeiro PENDING sem fonte autorizada
- [ ] Symlink/path hardening storage
- [ ] Limites de decode/timeout OCR
- [ ] Redis/MySQL secrets e rede endurecidos
- [ ] Testes de falha FS/symlink/bomb/hang

---

## 10. Encerramento

**Conclusão:** arquitectura de concorrência/recuperação **madura para staging / revisão de produção**, **não** certificável como “pronta para produção” só porque os 123 testes passam.

- Relatório apenas documental; **sem implementação**
- Aguarda revisão e aprovação antes de qualquer correcção
- Sprint B **não** iniciada
- Não declarar o ZPI pronto para produção apenas porque os testes passam
