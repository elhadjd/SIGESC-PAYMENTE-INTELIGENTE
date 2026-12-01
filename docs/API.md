# API REST — `/api/v1`

Autenticação:

- **Admin**: `Authorization: Bearer <jwt>`
- **Aplicação consumidora**: `X-API-Key: zpi_…` (ou Bearer com a chave de API)

## Health

| Método | Caminho | Auth | Descrição |
|--------|---------|------|-----------|
| GET | `/health/live` | Não | Liveness |
| GET | `/health/ready` | Não | DB + Redis |

## Auth

| Método | Caminho | Auth | Descrição |
|--------|---------|------|-----------|
| POST | `/auth/bootstrap` | Token bootstrap | Cria 1.º tenant + admin |
| POST | `/auth/login` | Não | JWT admin |
| GET | `/auth/me` | Admin | Perfil |

## Aplicações

| Método | Caminho | Auth | Descrição |
|--------|---------|------|-----------|
| GET/POST | `/applications` | Admin | Listar / criar |
| GET/PATCH | `/applications/{id}` | Admin | Detalhe / atualizar |
| GET/POST | `/applications/{id}/credentials` | Admin | Credenciais (chave completa só na criação) |
| POST | `/applications/{id}/credentials/{cid}/revoke` | Admin | Revogar |
| POST | `/applications/{id}/credentials/{cid}/rotate` | Admin | Rodar |

## Documentos

| Método | Caminho | Auth | Descrição |
|--------|---------|------|-----------|
| POST | `/documents` | App | Upload multipart → **202** |
| GET | `/documents` | Admin | Lista / filtros |
| GET | `/documents/manual-review/queue` | Admin | Fila de revisão |
| GET | `/documents/{id}` | Admin ou App | Metadados |
| GET | `/documents/{id}/file` | Admin ou App | Download autorizado |

Campos form do upload: `file` (obrigatório), `external_reference`, `idempotency_key`,
`expected_amount`, `expected_currency`, `expected_beneficiary`, `expected_account`,
`expected_reference`, `expected_date`. Header opcional: `Idempotency-Key`.

Idempotência (Sprint A1): âmbito `(tenant_id, application_id, idempotency_key)`.
Mesma chave com conteúdo/metadados diferentes → **HTTP 409**. Aplicações diferentes
nunca partilham o documento. Ver `docs/API_CONTRACT.md`.

## Análises

| Método | Caminho | Auth | Descrição |
|--------|---------|------|-----------|
| GET | `/analyses/{id}` | Admin ou App | Resultados estruturados |

Resposta inclui separadamente: `document_quality_score`, `fraud_risk_score`,
`financial_verification_status` (**PENDING** até fonte financeira autorizada),
`extracted_fields`, `verification_checks`, `fraud_alerts`, `processing_status`.

## Settings

| Método | Caminho | Auth | Descrição |
|--------|---------|------|-----------|
| GET | `/settings` | Admin | Parâmetros da plataforma |
