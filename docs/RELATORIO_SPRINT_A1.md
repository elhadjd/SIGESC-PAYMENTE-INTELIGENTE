# Relatório de entrega — Sprint A1

**ZYVO Payment Intelligence (ZPI)**  
**Tema:** Correção da deduplicação SHA-256 e idempotência  
**Branch:** `cursor/zpi-phase1-foundation-96b7`  
**PR:** https://github.com/elhadjd/SIGESC-PAYMENTE-INTELIGENTE/pull/1  
**Data:** 2026-11-30 (America/New_York)

---

## 1. Problema original

A constraint `UniqueConstraint(tenant_id, sha256)` permitia que uma aplicação recebesse o ID e metadados de um documento previamente enviado por outra aplicação do mesmo tenant.

Exemplo:

1. SIGESC envia um comprovativo e recebe o documento D1.
2. HOTEL envia exatamente o mesmo ficheiro.
3. O backend encontra a violação de unicidade e devolve o documento D1.
4. HOTEL recebe uma referência pertencente ao SIGESC.

Este comportamento é proibido.

---

## 2. Arquitetura adotada

Separação obrigatória de três conceitos:

### A. Idempotência da requisição

- Âmbito: `(tenant_id, application_id, idempotency_key)`
- Constraint UNIQUE real na base de dados
- Mesma aplicação + mesma chave + mesmo conteúdo → resultado original
- Mesma aplicação + mesma chave + conteúdo diferente → HTTP 409
- Aplicações ou tenants diferentes → nunca partilham a resposta idempotente
- Comparação de conteúdo via SHA-256 + metadados relevantes (`external_reference`, `expected_*`)

### B. Registo documental

- Cada aplicação tem o seu próprio registo documental
- O mesmo SHA-256 em aplicações diferentes gera documentos independentes (IDs, análises, associações e permissões próprias)
- Nunca se devolve um documento pertencente a outra aplicação

### C. Deteção antifraude

- A repetição do mesmo SHA-256 no mesmo tenant pode gerar o indicador interno `hash_reused_in_tenant`
- Não devolve ID, nome da aplicação, estado, campos extraídos nem acesso à análise original
- Não reutiliza automaticamente a análise anterior

### Concorrência

- Proteção via constraint UNIQUE + transações + tratamento de `IntegrityError`
- Após colisão de idempotência, reconsulta apenas no âmbito `(tenant, application, key)`
- Colisão de idempotência não é confundida com “colisão de hash documental” cross-app

### Armazenamento físico

- Sem partilha física de ficheiros entre aplicações nesta sprint
- Cada upload gera armazenamento independente conforme a arquitetura atual

---

## 3. Ficheiros alterados

| Área | Ficheiros |
|------|-----------|
| Modelo | `backend/app/models/document.py` |
| Serviço | `backend/app/services/document_service.py`, `backend/app/services/idempotency.py` (novo), `backend/app/services/processing.py` |
| Repositório | `backend/app/repositories/document_repo.py` |
| API | `backend/app/api/v1/documents.py` |
| Engines | `backend/app/engines/antifraud/engine.py`, `backend/app/engines/verification/engine.py` |
| Migration | `backend/alembic/versions/002_document_idempotency_scope.py` (novo) |
| Testes | `backend/tests/integration/test_dedup_idempotency.py`, `test_mysql_concurrency.py`, ajustes em API/unit |
| Docs | `docs/ARCHITECTURE.md`, `DATABASE.md`, `API_CONTRACT.md`, `SECURITY.md`, `API.md`, `AUDITORIA_FASE2.md` |

---

## 4. Migrations criadas

| Revision | Descrição |
|----------|-----------|
| `002` | `002_document_idempotency_scope.py` — incremental; **não edita** a `001` |

Comportamento:

- Preserva documentos existentes
- Antes de criar a nova UNIQUE, diagnostica duplicados `(tenant_id, application_id, idempotency_key)` e **aborta** com mensagem clara se existirem
- Não elimina documentos automaticamente
- Downgrade seguro quando não há SHAs duplicados por tenant; caso contrário aborta com diagnóstico

Testado em:

- Base MySQL limpa: upgrade → downgrade → upgrade
- Base criada com estrutura Fase 1 (`001` + documento seed) → upgrade `002` com documento preservado

---

## 5. Constraints anteriores e novas

| Constraint / índice | Antes (Fase 1) | Depois (Sprint A1) |
|---------------------|----------------|--------------------|
| `uq_document_tenant_sha256 (tenant_id, sha256)` | UNIQUE | **Removida** |
| `uq_document_tenant_app_idempotency (tenant_id, application_id, idempotency_key)` | — | **UNIQUE** |
| `ix_documents_tenant_sha256` | — | Índice não-único (antifraude) |
| `ix_documents_tenant_app_sha256` | — | Índice não-único (lookup) |

**Nota MySQL:** UNIQUE permite múltiplos `NULL` em `idempotency_key`, pelo que uploads sem chave permanecem linhas independentes.

---

## 6. Testes adicionados

### `tests/integration/test_dedup_idempotency.py`

Cenários de isolamento, idempotência, HTTP 409, antifraude sem leak, contratos de endpoint.

### `tests/integration/test_mysql_concurrency.py`

Validação real em MySQL 8.4 (Compose `:3307`):

1. Mesma aplicação, mesma chave, mesmo conteúdo → resposta idempotente  
2. Mesma aplicação, mesma chave, conteúdo diferente → conflito  
3. Aplicações diferentes, mesmo SHA → duas linhas  
4. Constraint UNIQUE enforced via `IntegrityError`  
5. Requisições concorrentes com a mesma chave → uma operação  
6. Requisições concorrentes com chaves diferentes → dois documentos  
7. Falha de enqueue/transação → sem registo órfão  

(Os cenários de isolamento cross-tenant / consulta de análise estão cobertos no suite de dedup + smoke E2E.)

---

## 7. Resultados reais

| Verificação | Resultado |
|-------------|-----------|
| `pytest` completo | **47 passed** |
| Ruff | **All checks passed** |
| Mypy (`app`) | **Success: no issues found in 59 source files** |
| Migration upgrade (limpa + Fase 1) | **OK** |
| Migration downgrade + upgrade novamente | **OK** |
| Testes de concorrência MySQL | **6 passed** |
| Smoke E2E upload + análise + isolamento cross-app | **A1 SMOKE PASS** |

Smoke E2E observado:

- SIGESC e HOTEL (mesmo tenant) enviaram o mesmo PDF → IDs distintos  
- Replay idempotente SIGESC → mesmo ID  
- HOTEL **não** conseguiu consultar o documento nem a análise do SIGESC  
- Análise SIGESC concluída com `financial_verification_status == PENDING`

---

## 8. Limitações conhecidas

- Sem otimização de armazenamento partilhado de blobs entre aplicações (propositado nesta sprint)
- Downgrade de `002` não é possível se já existirem documentos com o mesmo SHA no mesmo tenant
- Indicador antifraude `hash_reused_in_tenant` reutiliza temporariamente o campo `error_message` até existir coluna dedicada
- Uploads sem `idempotency_key` não são deduplicados por UNIQUE (comportamento MySQL com NULL)

---

## 9. Riscos ainda existentes

- Restantes problemas da auditoria Fase 2 **não** foram corrigidos nesta sprint (A2+ não iniciada)
- Sem camada de blobs partilhados, o armazenamento cresce linearmente com uploads idênticos cross-app
- Isolamento depende de queries sempre filtradas por `application_id` — regressões futuras em novos endpoints devem ser cobertas por testes

---

## 10. Confirmação de produção

**Nenhuma configuração de produção foi alterada.**

Trabalho limitado a:

- Repositório local / branch / PR
- Stack Docker Compose local (MySQL `:3307`, API `:18100`, Redis `:6380`)
- Bases de teste locais (`zpi_a1_test`, `zpi_mig_clean`, `zpi_mig_phase1`)

---

## Critério de conclusão

> Duas aplicações do mesmo tenant podem enviar o mesmo comprovativo sem que uma receba qualquer referência, metadado ou acesso ao documento da outra.

**Cumprido.** Sprint A2 **não** iniciada.
