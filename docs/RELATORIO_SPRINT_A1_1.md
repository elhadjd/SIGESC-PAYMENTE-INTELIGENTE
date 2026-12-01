# Relatório de entrega — Sprint A1.1

**ZYVO Payment Intelligence (ZPI)**  
**Tema:** Hardening da idempotência e do indicador antifraude  
**Branch:** `cursor/zpi-sprint-a1-1-hardening-96b7`  
**Base:** `cursor/zpi-phase1-foundation-96b7`  
**Data:** 2026-12-01 (America/New_York)

---

## 1. Problemas corrigidos

### Fingerprint da idempotência

A concatenação com `|` em `idempotency.py` permitia ambiguidades quando os
valores continham o próprio separador.

### Indicador antifraude em `error_message`

O marcador `hash_reused_in_tenant` misturava sinal antifraude com erros
operacionais e era exposto no detalhe do documento (e limpo no sucesso do worker).

---

## 2. Correções

### Fingerprint canónico (JSON)

- Payload com campos nomeados + normalização consistente
- `json.dumps(..., sort_keys=True, separators=(",", ":"), ensure_ascii=False)`
- SHA-256 sobre UTF-8 da representação canónica
- Âmbito inalterado: `(tenant_id, application_id, idempotency_key)`

### Campo `duplicate_hash_in_tenant`

- Boolean persistente, independente de `error_message`
- Intake e worker usam a coluna; worker pode promover o flag se descobrir reuso
- **Não** exposto no contrato consumer `GET /documents/{id}` (reservado a
  contexto interno/worker; antifraude visível ao consumidor continua via
  `fraud_alerts` da **própria** análise)
- Sem IDs ou metadados de outras aplicações

---

## 3. Ficheiros alterados

| Área | Ficheiros |
|------|-----------|
| Idempotência | `backend/app/services/idempotency.py` |
| Modelo | `backend/app/models/document.py` |
| Intake / worker logic | `document_service.py`, `processing.py` |
| Migration | `backend/alembic/versions/003_duplicate_hash_in_tenant.py` |
| Testes | `tests/unit/test_idempotency_fingerprint.py`, ajustes em `test_dedup_idempotency.py` |
| Docs | `ARCHITECTURE.md`, `DATABASE.md`, `SECURITY.md`, `API_CONTRACT.md`, este relatório |

Migrations `001` e `002` **não** foram editadas.

---

## 4. Migration `003`

- Adiciona `documents.duplicate_hash_in_tenant BOOLEAN NOT NULL DEFAULT 0`
- Migra marcador legacy `error_message = 'hash_reused_in_tenant'` → coluna = 1 e limpa a mensagem
- Preserva todas as linhas
- **Downgrade:** remove a coluna; **não** reescreve o flag em `error_message` (limitação documentada)

---

## 5. Resultados

| Verificação | Resultado |
|-------------|-----------|
| `pytest` | **54 passed** |
| Ruff | OK |
| Mypy | OK (59 ficheiros) |
| Alembic upgrade → downgrade 002 → upgrade 003 | OK (incl. remap legacy) |
| MySQL concurrency | **6 passed** |

---

## 6. Limitações

- `duplicate_hash_in_tenant` não está na API consumer (decisão: interno)
- Downgrade de `003` perde o booleano persistido (re-deteção via SHA no worker)
- Sem alterações a Redis, Docker, autenticação ou Sprint A2

---

## 7. Produção

Nenhuma configuração de produção foi alterada. Sprint A2 **não** iniciada.
