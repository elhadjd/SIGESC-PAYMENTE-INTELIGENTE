# Auditoria read-only — armazenamento ZPI (Sprint A2 · diagnóstico)

**ZYVO Payment Intelligence (ZPI)**  
**Tema:** Riscos de ficheiros órfãos, falhas de upload e inconsistências storage ↔ MySQL  
**Tipo:** Auditoria exclusivamente de leitura (sem implementação)  
**Data:** 2026-12-01 (America/New_York)  
**Branch de referência:** trabalho sobre a base com Sprints A1 / A1.1 aplicadas

---

## Veredicto: PARTIAL

A Sprint A1 adicionou limpeza best-effort em falhas capturadas (`_cleanup_orphan_file`), o que melhora o P1 original da Fase 2 (`docs/AUDITORIA_FASE2.md`). Continuam gaps estruturais: gravação antes do commit, sem reconciliação pós-crash, upload full-buffer em RAM, limite de tamanho só *depois* da leitura, e testes que não assertam ausência do ficheiro em disco.

Nenhum ficheiro de código foi alterado nesta auditoria. A implementação da Sprint A2 **não** foi iniciada.

---

## Âmbito analisado

| Área | Ficheiros |
|------|-----------|
| Intake | `backend/app/services/document_service.py` |
| Storage | `backend/app/services/storage.py` |
| API upload/download | `backend/app/api/v1/documents.py` |
| Validação | `backend/app/services/file_validation.py` |
| Processamento | `backend/app/services/processing.py` (leitura do ficheiro) |
| Modelo / repo | `backend/app/models/document.py`, `backend/app/repositories/document_repo.py` |
| Config | `backend/app/config.py` (`max_upload_bytes`, `storage_root`) |
| Testes | `tests/integration/test_mysql_concurrency.py`, `tests/unit/test_file_validation.py`, uploads em testes de API/dedup |

**Restrições respeitadas:** sem alterações a código, migrations 001–003, idempotência, Redis, autenticação, rate limiting, frontend ou produção.

---

## Sequência exacta actual

```text
1. POST /documents
2. await file.read()          → bytes inteiros em RAM  (documents.py)
3. [idempotency hit?]         → return early, sem write
4. validate_upload(content)   → size/MIME/pages; max_upload_bytes AFTER read
5. [idempotency recheck]
6. hash_seen_elsewhere (DB)
7. document_id = new_uuid()
8. storage.save(...)          → mkdir + write original{ext} + chmod 600
                               ⚠ FORA do try/except
9. try:
     add Document + ProcessingJob
     flush
     queue.enqueue (Redis)     → antes do commit
     audit + commit
   except IntegrityError | Exception:
     rollback
     _cleanup_orphan_file(stored_path)
```

**Layout físico:**

```text
STORAGE_ROOT/<tenant_id>/<yyyy>/<mm>/<document_id>/original{ext}
```

(`StorageService._tenant_dir` — `application_id` **não** entra no path.)

---

## Problemas classificados

### P1 — Ficheiro órfão se o processo morrer entre `save` e cleanup/commit

| Campo | Detalhe |
|-------|---------|
| **Onde** | `DocumentService.accept_upload` (`storage.save` fora do `try`); `StorageService.save` |
| **Cenário** | SIGKILL / OOM / crash do contentor após write e antes de `commit` ou do `except` |
| **Efeito** | Directório + ficheiro em disco; zero row MySQL; sem GC no boot |
| **Solução recomendada** | Write em staging (`…/document_id/.partial` ou temp + rename **após** commit); ou DB-first com path provisório + finalize; job de reconciliação tenant-scoped |
| **Testes** | Simular kill pós-`save`; reconciler dry-run; assert path ausente se não há row |

### P1 — Limpeza só em excepções Python; falha de cleanup é silenciosa

| Campo | Detalhe |
|-------|---------|
| **Onde** | `DocumentService._cleanup_orphan_file` — `OSError` → `warning` |
| **Cenário** | Disco cheio / permissões / NFS stale no `unlink` |
| **Efeito** | Órfão permanente apesar do rollback |
| **Solução recomendada** | Retry + métrica/alerta; fila de “pending deletes”; reconciler |
| **Testes** | Monkeypatch `unlink` → `OSError`; assert telemetria / retry |

### P1 — Upload carrega o ficheiro inteiro em RAM; limite de tamanho pós-leitura

| Campo | Detalhe |
|-------|---------|
| **Onde** | `upload_document` → `await file.read()`; `validate_upload` (check `max_upload_bytes`) |
| **Cenário** | Cliente envia body ≫ 15 MB (ou N uploads paralelos a 15 MB) |
| **Efeito** | Pressão de memória / DoS antes de `too_large`; Starlette pode spoolar multipart em temp, mas `read()` materializa tudo |
| **Solução recomendada** | Streaming para ficheiro temp com hard cap durante a leitura; rejeitar por `Content-Length` quando presente; validação sobre spooled file |
| **Testes** | Stream > max aborta mid-read; N uploads concorrentes sob teto de memória |

### P1 — Enqueue Redis antes do commit MySQL

| Campo | Detalhe |
|-------|---------|
| **Onde** | `DocumentService.accept_upload` (enqueue → depois `commit`) |
| **Cenário** | `enqueue` OK → `commit` falha → rollback + delete ficheiro |
| **Efeito** | Mensagem Redis para `job_id` / `document_id` inexistentes (órfão de fila); worker falha ou no-op |
| **Solução recomendada** | Outbox na mesma TX; ou commit DB → depois enqueue com retry; ou enqueue só após commit com compensação |
| **Testes** | Commit fail após enqueue mock; assert ausência de mensagem processável / dead-letter |

### P2 — Sem mecanismo de recuperação de órfãos após reinício

| Campo | Detalhe |
|-------|---------|
| **Onde** | Ausente (só `DocumentQueue.recover_stale` para a processing list Redis) |
| **Cenário** | Restart API/worker com dirs órfãos acumulados |
| **Efeito** | Disco cresce indefinidamente |
| **Solução recomendada** | Reconciler periódico: walk `STORAGE_ROOT/<tenant_id>/…/<document_id>/`; cruzar com `documents.id` **do mesmo tenant**; nunca atravessar outros tenants; grace period (ex. mtime > 1h) |
| **Testes** | Órfão artificial vs doc válido; assert só órfãos apagados; tenant B intocado |

### P2 — Path traversal defense-in-depth frágil

| Campo | Detalhe |
|-------|---------|
| **Onde** | `StorageService.read` — `startswith(str(root))` sem separador de path |
| **Cenário** | `stored_path` manipulável (DB comprometida) → bypass clássico `storage` vs `storage_evil` |
| **Solução recomendada** | `Path.resolve().is_relative_to(root.resolve())` |
| **Testes** | Paths irmãos / `..` |

### P2 — Identificação de órfãos sem `application_id` no path

| Campo | Detalhe |
|-------|---------|
| **Onde** | `StorageService._tenant_dir` |
| **Cenário** | GC por tenant é possível via `document_id`; isolamento por app depende só do MySQL |
| **Efeito** | Aceitável se GC junta path → `documents.id` + `tenant_id`; risco se alguém apagar por SHA/path sem JOIN |
| **Solução recomendada** | GC sempre: path tenant → UUID → `SELECT id FROM documents WHERE id=? AND tenant_id=?`; nunca apagar só por SHA |
| **Testes** | Tentativa de GC cross-tenant / por SHA deve falhar |

### P2 — Concorrência upload × limpeza futura

| Campo | Detalhe |
|-------|---------|
| **Onde** | Hoje não há GC; risco ao introduzir reconciler |
| **Cenário** | GC apaga dir enquanto upload ainda escreve / commit em voo |
| **Solução recomendada** | Marker `.complete` só após commit; grace por mtime; lock por `document_id`; nunca apagar paths com row `RECEIVED`/`QUEUED` recente |
| **Testes** | Upload lento + GC paralelo |

### P2 — Cleanup pode deixar dirs pai vazios / parciais

| Campo | Detalhe |
|-------|---------|
| **Onde** | `_cleanup_orphan_file` remove só ficheiro + 1 parent; `save` faz `mkdir` antes do write |
| **Cenário** | Write falha a meio → dir sem `original*` ou ficheiro parcial; se `save` lança, cleanup do service **não** corre |
| **Solução recomendada** | Write atómico (temp + rename); cleanup do dir `document_id` completo em falha de `save` |
| **Testes** | Interromper write; assert dir limpo |

### P2 — `original_filename` em `Content-Disposition`

| Campo | Detalhe |
|-------|---------|
| **Onde** | `documents.download_document_file` / campo `original_filename` |
| **Cenário** | Filename com CR/LF → possível header injection |
| **Solução recomendada** | Sanitizar basename / charset seguro |
| **Testes** | Upload com filename contendo `\r\nX-Injected: 1` |

---

## Respostas às verificações obrigatórias

| # | Achado |
|---|--------|
| 1 | Sequência: save físico → objectos ORM → flush → Redis enqueue → commit |
| 2 | Em `Exception` / `IntegrityError`: rollback + delete best-effort; **não** cobre crash do processo |
| 3 | Multip temp do Starlette: responsabilidade do framework; storage ZPI permanente pode ficar órfão; falha a meio de `save` sem cleanup do service |
| 4 | **Full buffer** — `await file.read()` + `write(content)` |
| 5 | Limite **15 MB** (`max_upload_bytes`) só em `validate_upload` **após** leitura completa |
| 6 | Cleanup usa UUID novo → baixo risco de apagar docs válidos; GC futuro precisa de grace/markers |
| 7 | Órfãos: walk por `tenant_id` no path + join `documents.id`; **não** varrer outros tenants; app via DB |
| 8 | **Não** existe reconciler de storage no restart |
| 9 | Sem job de limpeza hoje; desenho futuro deve evitar race com uploads |
| 10 | Lacunas de teste listadas abaixo |

---

## Testes existentes vs em falta

### Existente

- `test_mysql_failed_transaction_no_orphan_row` — asserta apenas **row** MySQL = 0 (não asserta ficheiro em disco).
- Validação de tamanho em `test_file_validation.py` (pós-buffer).

### Em falta (necessários para integridade do armazenamento)

1. Após falha de enqueue/commit → path físico ausente  
2. Crash/kill entre save e commit → órfão detectável + reconciler  
3. `unlink` falha → comportamento definido  
4. Rejeição streaming > `max_upload_bytes` sem materializar tudo  
5. Enqueue OK + commit fail → sem mensagem “viva” inconsistente  
6. Reconciler não apaga doc válido / não cruza tenants  
7. `is_relative_to` / path traversal  
8. Upload cancelado a meio (disconnect) sem residual em `STORAGE_ROOT`  
9. Write parcial / dir `document_id` limpo  

---

## Riscos de migração / incompatibilidade (para implementação futura)

- Mudar ordem (commit antes de ficheiro final) exige estado `RECEIVED` sem bytes ou path staging — contratos HTTP 202 actuais OK se `stored_path` só aponta para ficheiro finalizado  
- Reconciler destrutivo sem grace pode apagar uploads lentos  
- Outbox / enqueue pós-commit muda timing do worker (ligeiro atraso)  
- **Não** tocar migrations `001`, `002` ou `003` nem a idempotência A1/A1.1 para este tema  
- Sem shared blob layer: GC por path/UUID, não por SHA cross-app  

---

## Pontos positivos (já presentes)

- Storage privado + `chmod 600` + download autenticado  
- Path inclui `tenant_id` (base para GC isolado)  
- Compensação em excepções Python após A1  
- Validação magic / MIME / pages; teto configurável 15 MB (pós-read)  
- Idempotência evita rewrite em replay  

---

## Nota sobre a auditoria Fase 2

A entrada **P1 — Ficheiros órfãos no disco** em `docs/AUDITORIA_FASE2.md` afirmava que o rollback não apagava o ficheiro. Após A1, o `except` chama `_cleanup_orphan_file`. Esta auditoria A2 actualiza o diagnóstico: a limpeza existe para excepções capturadas, mas **não** cobre crash, falha de `unlink`, nem reconciliação.

---

## Prioridade recomendada (quando houver aprovação para implementar)

1. Assert + garantir delete em disco nos paths de falha; staging / atomic finalize  
2. Cap de leitura streaming / `Content-Length`  
3. Ordenação commit ↔ enqueue (outbox)  
4. Reconciler tenant-scoped com grace  
5. `is_relative_to` + testes de isolamento GC  

---

## Confirmações

- Nenhuma configuração de produção foi acedida ou alterada.  
- Nenhuma migration ou código foi modificado nesta entrega.  
- Implementação da Sprint A2 **aguarda aprovação** após revisão deste relatório.
