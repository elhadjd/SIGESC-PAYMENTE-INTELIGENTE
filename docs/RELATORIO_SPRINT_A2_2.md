# Relatório de entrega — Sprint A2.2

**ZYVO Payment Intelligence (ZPI)**  
**Tema:** Reconciliação e recuperação de ficheiros órfãos  
**Branch:** `cursor/zpi-sprint-a2-2-reconciler-96b7`  
**Base:** `cursor/zpi-sprint-a2-1-streaming-96b7`  
**Data:** 2026-12-01 (America/New_York)

---

## Auditoria inicial (código actual)

| Componente | Achado |
|------------|--------|
| `StorageService` | Staging em `STORAGE_ROOT/.staging/up-*.part`; finalize com `os.replace`; layout `…/<tenant>/<yyyy>/<mm>/<document_id>/original{ext}` |
| `DocumentService.accept_upload` | Finalize físico **antes** do commit MySQL; cleanup best-effort em excepções; após A2.2 escreve marker `.complete` pós-commit |
| `Document.status` | `RECEIVED`, `QUEUED`, `PROCESSING`, `COMPLETED`, `FAILED`, `MANUAL_REVIEW` |
| Escrita/eliminação | `create_staging`, `write_staging_chunk*`, `finalize_staging*`, `save*`, `cleanup_path`, `StagingFile.cleanup` |
| Isolamento | `tenant_id` no path; consultas de documento devem usar `(id, tenant_id)` |

---

## Ficheiros alterados

| Ficheiro | Papel |
|----------|-------|
| `backend/app/services/storage_reconciler.py` | **Novo** — reconciliador |
| `backend/app/api/v1/admin_storage.py` | **Novo** — `POST /admin/storage/reconcile` (JWT admin) |
| `backend/app/api/v1/router.py` | Regista router admin |
| `backend/app/services/storage.py` | Lease de actividade + marker `.complete` |
| `backend/app/services/document_service.py` | `mark_document_complete` após commit |
| `backend/app/config.py` | `storage_reconcile_grace_seconds` (3600), lock timeout |
| Testes unitários + MySQL | `test_storage_reconciler.py`, `test_mysql_storage_reconciler.py` |
| Este relatório | `docs/RELATORIO_SPRINT_A2_2.md` |

Migrations `001`–`003` **não** alteradas. Sem Outbox / Redis reorder.

---

## Arquitectura do reconciliador

1. Adquire lock exclusivo `STORAGE_ROOT/.reconcile.lock` (`fcntl`).  
2. **Staging:** analisa `up-*.part`; actividade via **lease** `*.part.lease` (não só mtime).  
3. **Finais:** walk apenas `STORAGE_ROOT/<uuid-tenant>/…/<uuid-doc>/`; consulta MySQL com **`(Document.id, Document.tenant_id)`**; sem row + past grace → órfão.  
4. **Missing files:** lista documentos do tenant; se `stored_path` ausente → `REPORT_ONLY` + classificação (`transient` / `storage_failure` / `lost_document` / `needs_admin`). **Nunca** apaga a row.  
5. `dry_run=True` (default): só propõe; `dry_run=False`: elimina órfãos/staging confirmados.  
6. Falha de query DB → **nunca** apaga (`PRESERVED_UNSAFE`).  
7. Falha de `unlink` → regista e continua.

Endpoint: `POST /api/v1/admin/storage/reconcile?dry_run=true|false` — scoped ao `tenant_id` do JWT admin; sem caminhos absolutos na resposta.

---

## Isolamento multi-tenant

- Path → `tenant_id` + `document_id` (UUIDs).  
- Lookup: `WHERE id=? AND tenant_id=?`.  
- Admin endpoint força `ctx.tenant_id` (não cruza tenants).  
- Sem deletes por SHA-256.  
- Findings públicos: IDs do próprio tenant apenas; paths relativos.

---

## Concorrência com uploads

- Grace configurável (default **3600s**).  
- Staging: lease actualizado a cada chunk; lease fresco ⇒ activo.  
- Finais: marker `.complete` após commit; candidatos recentes preservados.  
- Lock de reconciliação impede duas execuções destrutivas sobrepostas.  
- Estados `RECEIVED`/`QUEUED`/`PROCESSING` influenciam classificação de missing files (transitório).

---

## Dry-run (ambiente de teste)

Exemplo local: órfão antigo + staging abandonado → stats com `orphan_finals_found` / `abandoned_staging_found`, actions `would_delete`, ficheiros **ainda presentes** após dry-run.

---

## Testes e resultados

| Suite | Resultado |
|-------|-----------|
| pytest completo | **84+ passed** (incl. 13 unit A2.2 + 3 MySQL) |
| Ruff / Mypy | OK |
| MySQL 8.4 Compose `:3307` | OK |

Cobertura: dry-run, delete real, doc válido, tenant B intacto, recente/activo preservado, staging abandonado, DB fail ⇒ no delete, missing report-only, unlink fail continua, lock concorrente, endpoint admin.

---

## Limitações conhecidas

- Sem Outbox; crash entre finalize e commit ainda cria órfão até passar o grace + reconcile.  
- Lease/mtime dependem do relógio do host.  
- Dirs `yyyy/mm` vazios após limpeza profunda não são varridos agressivamente além do `document_id` dir.  
- Worker ainda lê ficheiros full-buffer (fora de A2.2).

---

## Confirmações

- Produção não acedida nem alterada.  
- Migrations `001`–`003` intactas.  
- Sprint A2 **não** concluída — apenas **A2.2**. A2.3 não iniciada.
