# Relatório de entrega — Sprint A2.1

**ZYVO Payment Intelligence (ZPI)**  
**Tema:** Upload streaming e escrita atómica  
**Branch:** `cursor/zpi-sprint-a2-1-streaming-96b7`  
**Base:** `cursor/zpi-sprint-a1-1-hardening-96b7`  
**Data:** 2026-12-01 (America/New_York)

---

## Âmbito

Esta entrega cobre **apenas A2.1**. Não declara a Sprint A2 concluída.  
Não implementa Outbox, reconciler/GC, nem altera a ordem Redis ↔ MySQL.

---

## Ficheiros alterados

| Ficheiro | Alteração |
|----------|-----------|
| `backend/app/services/storage.py` | Staging em `STORAGE_ROOT/.staging/`, `finalize` com `os.replace` + fsync |
| `backend/app/services/upload_stream.py` | **Novo** — leitura em chunks + hard cap + cleanup |
| `backend/app/services/file_validation.py` | `validate_upload_path` (header + PyMuPDF/PIL por path) |
| `backend/app/services/document_service.py` | Aceita `streamed=StreamedUpload`; finalize atómico |
| `backend/app/api/v1/documents.py` | Remove `await file.read()`; usa streaming |
| `backend/tests/unit/test_upload_stream.py` | **Novo** |
| `backend/tests/integration/test_upload_streaming_api.py` | **Novo** |
| Este relatório | `docs/RELATORIO_SPRINT_A2_1.md` |

Migrations `001`–`003` **não** alteradas. Fingerprint/idempotência A1/A1.1 **não** alterados.

---

## Arquitectura de streaming

1. Opcional: rejeitar cedo se `Content-Length` > `max_upload_bytes + 1 MiB` (folga multipart).  
2. Criar staging `STORAGE_ROOT/.staging/up-<uuid>.part`.  
3. Ler `UploadFile` em blocos (64 KiB); acumular tamanho + SHA-256.  
4. Se `total > max_upload_bytes` → apagar staging e `FileValidationError(too_large)`.  
5. Validar via `validate_upload_path` (magic bytes do header; PDF/imagem no path).  
6. `finalize_staging` → destino final `…/<document_id>/original{ext}` com `os.replace`.  
7. Transacção MySQL + enqueue Redis (ordem **inalterada** nesta sprint).

Idempotência: hash do stream usado no fingerprint; em hit, staging é removido e o documento existente é devolvido.

---

## Escrita atómica

- Staging e destino no **mesmo** `STORAGE_ROOT` (mesmo filesystem).  
- Nome final só aparece após `os.replace` do `.part`.  
- `flush` + `fsync` do staging antes do rename; `chmod 600` no destino.  
- Falha de escrita/finalize → sem `original*` final; cleanup do staging.

---

## Cancelamentos e exceções

| Evento | Limpeza |
|--------|---------|
| Oversize durante read | Staging removido em `upload_stream` |
| Content-Length excessivo | Sem staging criado |
| MIME/validação inválida | Staging removido no service (+ API) |
| `ClientDisconnect` | Staging removido; excepção propagada |
| Falha DB após finalize | `_cleanup_orphan_file` no path final (como A1) |
| Falha de cleanup | Log operacional (`error_type=…`) **sem** paths internos na resposta HTTP; não mascara a excepção original |

---

## Testes e resultados

| Verificação | Resultado |
|-------------|-----------|
| `pytest` completo | **68 passed** |
| Ruff | OK |
| Mypy | OK (60 ficheiros) |
| MySQL concurrency | **6 passed** |
| `docker compose build api worker` | OK |

Cenários A2.1 cobertos: upload válido, oversize mid-read, Content-Length early reject, chunks (sem `read()` integral), magic/MIME, falha de finalize sem final parcial, cleanup em validação/disconnect, stagings concorrentes distintos, idempotência e isolamento (suite existente).

---

## Limitações conhecidas

- O worker continua a usar `storage.read()` full-buffer na análise (fora de A2.1).  
- Ordem Redis enqueue → MySQL commit **não** corrigida (A2.x futura / Outbox).  
- Sem reconciler de órfãos pós-crash (A2.x futura).  
- Folga de 1 MiB no Content-Length HTTP vs hard cap exacto nos bytes do ficheiro.  
- `validate_upload(bytes)` mantido para testes unitários legados (path de compatibilidade).

---

## Confirmações

- Migrations `001`, `002`, `003` não modificadas.  
- Produção não acedida nem alterada.  
- Autenticação, rate limiting, frontend, Redis semantics e idempotência A1/A1.1 preservados.  
- Sprint A2 **não** está concluída — apenas A2.1.
