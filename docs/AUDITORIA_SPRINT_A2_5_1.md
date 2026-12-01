# Auditoria A2.5.1 — Worker Ownership, Lease e Atomic Queue Recovery

**ZYVO Payment Intelligence (ZPI)**  
**Tema:** Validação pós-A2.5 de concorrência, lease e recuperação Redis  
**Tipo:** Auditoria exclusivamente de leitura (sem implementação)  
**Data:** 2026-12-01 (America/New_York)  
**Branch auditada:** `cursor/zpi-sprint-a2-5-atomic-worker-claim-96b7`

---

## Veredicto: **PARTIAL**

A A2.5 eliminou o P0 de claim check-then-act e o drain global de `processing`. **Não** fecha a concorrência sob OCR longo nem a atomicidade Redis da recuperação: lease sem heartbeat mid-OCR, `process()` sem revalidar ownership antes de persistir, e `LREM`+`LPUSH` não atómicos com risco de perda silenciosa de mensagem.

Nenhum ficheiro de código foi alterado nesta auditoria. A Sprint B **não** foi iniciada.

---

## 1. Recuperação Redis (`DocumentQueue.recover_stale`)

Evidência:

```130:137:backend/app/services/queue.py
            if action == "requeue":
                # Only requeue if we still own the processing entry (avoid races
                # with a concurrent ACK from the active worker).
                removed = int(self.client.lrem(self.processing_key, 1, raw))
                if removed:
                    self.client.lpush(self.queue_key, raw)
                    requeued += 1
```

| # | Pergunta | Achado |
|---|----------|--------|
| 1 | `LREM` e `LPUSH` independentes? | **Sim** — duas chamadas Redis separadas |
| 2 | Janela de perda? | **Sim** — crash após `LREM` e antes de `LPUSH` remove a mensagem de *ambas* as listas |
| 3 | Morte após `LREM` | Mensagem perdida; job pode ficar `RUNNING`/claimável no MySQL **sem** entry Redis |
| 4 | Dois recuperadores | Segundo `LREM` → 0 → não faz `LPUSH` duplicado (**OK** para double-move) |
| 5 | Classificação MySQL stale? | **Sim** — `decide()` (L122) depois move; TOCTOU entre classify e `LREM` |
| 6 | Duplicados eternamente em `processing`? | Mitigado: claim perdido → ACK (`processor.py` 154–162). Entradas com lease fresco ficam até expiry + recover |
| 7 | MySQL recuperável sem mensagem Redis? | **Sim** — cenário LREM-sem-LPUSH; outbox já `PUBLISHED` não republica |

Mesmo padrão inseguro em `requeue()`:

```83:87:backend/app/services/queue.py
    def requeue(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload)
        self.client.lrem(self.processing_key, 1, raw)
        payload["attempt"] = int(payload.get("attempt", 0)) + 1
        self.client.lpush(self.queue_key, json.dumps(payload))
```

**Recover só no boot** (`processor.py` 94–98), **não** no loop do worker → jobs abandonados em `processing` só voltam quando outro worker arranca.

**Lua/atómico:** recomendado para `LREM+LPUSH` (e idealmente para `requeue`) — não implementar nesta auditoria.

---

## 2. Heartbeat e lease

| # | Pergunta | Achado |
|---|----------|--------|
| 1 | Renew durante OCR? | **Não** |
| 2 | Periódico ou só início? | **Só uma vez** antes de `process` |
| 3 | Valida `locked_by` + estado? | **Sim** em `renew_job_lease` |
| 4 | Renew de lease alheio? | **Não** — `WHERE locked_by == worker_id AND status == RUNNING` |
| 5 | Persistir após perder lease? | **Sim — risco** — `process()` não revalida ownership no commit |
| 6 | OCR > timeout → dois processamentos? | **Sim**, se recover/claim ocorrer após expiry |
| 7 | Shutdown liberta ownership? | **Não** — SIGINT/SIGTERM só põe `_running = False`; job a meio fica com lease até timeout |

Evidência — renew único:

```165:172:backend/app/workers/processor.py
            if not renew_job_lease(db, claimed.id, worker_id):
                logger.warning("Lost lease before process job=%s — ack", job_id)
                queue.ack(payload)
                continue

            processor = DocumentProcessor(db)
            processor.process(claimed)
```

```131:152:backend/app/services/job_claim.py
def renew_job_lease(...):
    ...
        .where(
            ProcessingJob.id == job_id,
            ProcessingJob.locked_by == worker_id,
            ProcessingJob.status == JobStatus.RUNNING.value,
        )
```

Timeout default: `job_visibility_timeout_seconds = 300` (`config.py` ~41).

### Simulação conceptual: OCR > 300s

1. Worker A claim + renew → OCR longo.
2. `locked_at` envelhece past 300s.
3. Worker B arranca → `classify` → `REQUEUE` → claim CAS sucesso.
4. A e B em OCR em paralelo.
5. A termina e faz commit `SUCCEEDED` **sem** verificar se ainda é dono → pode limpar o lock de B e competir no estado do documento/analysis.

---

## 3. Caminho de `DocumentProcessor.process`

| Entry point | Uso | Claim? |
|-------------|-----|--------|
| `app/workers/processor.py` → `process(claimed)` | **Produção** | Sim, `try_claim_job` antes |
| `tests/integration/test_documents_api.py` | Testes | Não |
| `tests/integration/test_dedup_idempotency.py` | Testes | Não |
| `tests/integration/test_outbox.py` | Testes | Não |
| `test_mysql_worker_claim.py` (path feliz) | Testes | Sim (após claim) |

Legacy sem claim no serviço:

```102:111:backend/app/services/processing.py
        if job.status == JobStatus.RUNNING.value:
            ...
        elif job.status in (JobStatus.PENDING.value, JobStatus.RETRYING.value):
            # Direct invocation (tests / single-process tools) without prior claim
            job.status = JobStatus.RUNNING.value
            job.attempt += 1
```

- Produção: worker **não** contorna o claim.
- Serviço **não** exige ownership → claim só por convenção do worker.
- Recomendação: tornar claim (ou assert `locked_by`+lease fresco) obrigatório na camada de serviço em produção.

---

## 4. Criação de Analysis / `IntegrityError`

```348:376:backend/app/services/processing.py
            try:
                self.db.commit()
            except IntegrityError:
                self.db.rollback()
                existing_analysis = (...).first()
                ...
                if existing_analysis is None or reloaded_job is None or reloaded_doc is None:
                    raise
                if reloaded_doc.status not in terminal_doc:
                    reloaded_doc.status = final_status
                    ...
                reloaded_job.status = JobStatus.SUCCEEDED.value
                ...
                return existing_analysis
```

| Aspeto | Avaliação |
|--------|-----------|
| Rollback | Sim |
| Releitura do vencedor | Sim |
| Invisível após rollback | Improvável se o outro commitou; se `None` → re-raise |
| Não duplicar analyses | Constraint + catch — **OK** como backstop |
| Não regredir terminais | `if status not in terminal_doc` — **OK** para doc; job forçado a `SUCCEEDED` |

Não impede OCR duplicado nem commits de job sem ownership.

---

## 5. Problemas classificados

### P0 — Persistência sem revalidar ownership após lease perdido

| Campo | Detalhe |
|-------|---------|
| **Onde** | `processing.py` ~339–349 (e paths de falha ~395–406 limpam locks sem CAS de dono) |
| **Cenário** | OCR > visibility; B claim; A commit `SUCCEEDED` / clear lock |
| **Efeito** | dois processamentos; possível corrupção/limpeza do lock de B |

### P0/P1 — `LREM`+`LPUSH` não atómico → perda de mensagem

| Campo | Detalhe |
|-------|---------|
| **Onde** | `queue.py` 133–136; também `requeue` 83–87 |
| **Cenário** | kill entre `LREM` e `LPUSH` |
| **Efeito** | job claimável no MySQL, **zero** mensagem Redis; outbox não republica |

### P1 — Sem heartbeat durante OCR

| Campo | Detalhe |
|-------|---------|
| **Onde** | `processor.py` 165–171; ausência de renew em `processing.py` |
| **Efeito** | qualquer OCR > `job_visibility_timeout_seconds` torna o job “abandonado” |

### P1 — `recover_stale` só no startup

| Campo | Detalhe |
|-------|---------|
| **Onde** | `processor.py` 94–98 |
| **Efeito** | com workers estáveis, mensagens em `processing` com lease expirado não são varridas |

### P1 — `process()` aceita PENDING/RETRYING sem claim

| Campo | Detalhe |
|-------|---------|
| **Onde** | `processing.py` 107–111 |
| **Efeito** | qualquer caller futuro/admin script bypassa CAS |

### P2 — Shutdown não liberta lease

| Campo | Detalhe |
|-------|---------|
| **Onde** | `_handle_signal` 41–44 |
| **Efeito** | espera pelo timeout (até 300s) antes de recovery |

### P2 — TOCTOU classify → move

Mitigado em parte por claim CAS; ainda permite requeue enquanto A OCR com lease já expirado.

---

## 6. Cenários de falha reproduzíveis

1. Kill processo após `LREM` de recover, antes de `LPUSH` → mensagem desaparece.
2. Dois `recover_stale` concorrentes → no máximo um requeue (OK); não cobre perda LREM.
3. Mock OCR 400s com timeout 300s + boot de B → dual claim após expiry.
4. A perde lease; B claim; A faz commit final → A persiste sem ownership.
5. `DocumentProcessor(db).process(pending_job)` → RUNNING sem `try_claim_job`.
6. `renew_job_lease` false a meio (hoje só testável injectando lock alheio antes do renew pré-process).
7. Interrupção abrupta: coberto parcialmente (`test_abandoned_job_recoverable_after_lease_expiry`) via aging artificial de `locked_at` — **não** simula crash LREM/LPUSH.

---

## 7. Testes: existentes vs lacunas

| Cenário pedido | Estado |
|----------------|--------|
| 1. Crash entre LREM e LPUSH | **Em falta** |
| 2. Dois recuperadores simultâneos | **Em falta** (só “B não rouba lease fresco”) |
| 3. OCR > timeout | **Em falta** (só aging de `locked_at` sem OCR real paralelo) |
| 4. B tenta claim durante OCR de A (lease fresco) | **Coberto** (`test_recover_stale_does_not_steal_active_lease`, two-worker claim) |
| 5. A perde lease e tenta persistir | **Em falta** |
| 6. `process` directo sem claim | **Em falta** como teste de segurança; testes legados *usam* esse path |
| 7. Falha de renew | **Em falta** (renew só pré-process; sem assert de abort mid-flight) |
| 8. Recuperação após interrupção | **Parcial** — expiry + reclaim; não crash Redis a meio do move |

Análise conceptual (sem teste): perda LREM/LPUSH; dual OCR pós-timeout; commit sem ownership.

---

## 8. Correcções recomendadas (não implementar agora)

1. **Lua** (ou `MULTI`/`EXEC` equivalente) para mover `processing` → queue atomicamente; idem para `requeue`.
2. **Heartbeat** periódico durante OCR (`renew_job_lease`); abortar se renew falhar.
3. **CAS no commit final:** `UPDATE … WHERE locked_by=:me AND status=RUNNING` antes de marcar `SUCCEEDED` / escrever Analysis (ou abortar).
4. **`recover_stale` periódico** no loop do worker (não só boot).
5. **Reconciliation MySQL→Redis** para jobs `RUNNING`/`RETRYING`/`PENDING` sem mensagem (mitiga perda LREM).
6. Remover ou fechar o path PENDING→RUNNING em `process()` fora de testes (flag/`require_claim=True`).

---

## 9. Impacto A1–A2.5

| Camada | Impacto |
|--------|---------|
| A1 / A1.1 idempotência upload | Intacto |
| A2.1 storage / A2.2 reconcile | Intacto |
| A2.3 outbox at-least-once | Intacto; não compensa mensagem Redis perdida pós-`PUBLISHED` |
| A2.5 claim CAS | **Válido** para contention com lease fresco |
| A2.5 recover | Melhor que drain global; **ainda não** atómico nem contínuo |

---

## 10. Encerramento

**PARTIAL:** multi-worker com lease fresco está substancialmente mais seguro que na A2.4; os riscos residuais materiais são (1) commit sem ownership após expiry, (2) move Redis não atómico, (3) ausência de heartbeat mid-OCR, (4) recover só no startup.

- Relatório apenas documental; **sem implementação**
- Aguarda revisão e aprovação antes de qualquer correcção
- Sprint B **não** iniciada
