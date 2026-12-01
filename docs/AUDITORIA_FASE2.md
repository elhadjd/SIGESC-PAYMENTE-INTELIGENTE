# Relatório de Auditoria Técnica e Segurança — ZPI Fase 1

**Âmbito:** análise read-only do código no repositório aberto.  
**Não** se declara prontidão para produção.  
**Não** foram feitas alterações durante a auditoria (fase de análise).

**Data da auditoria:** 30 de novembro de 2026 (America/New_York)

---

## 1. Resumo executivo

A Fase 1 entrega uma **fundação funcional real** (API, worker, OCR local, dashboard, Compose). A separação crítica **documento ≠ confirmação financeira** está implementada e coberta por testes. O isolamento **entre tenants** existe nos endpoints de leitura.

Há, contudo, riscos **P0/P1** que impedem uso seguro em produção multi-aplicação no mesmo tenant, nomeadamente:

1. **Deduplicação SHA-256 ao nível do tenant** devolve o documento de outra aplicação (fuga de metadados / BOLA parcial).
2. **Orphan files** e corridas de fila Redis.
3. **MySQL/Redis publicados sem autenticação Redis** e secrets fracos por omissão.
4. **Rate limit in-memory** e **jobs sem TTL** inadequados para produção.

**Veredicto:** adequado como protótipo/integração controlada; **não** pronto para produção sem o plano de correções abaixo.

---

## 2. Arquitetura efetivamente implementada

| Camada | Existente no código |
|--------|---------------------|
| API | FastAPI `/api/v1` — auth, applications, documents, analyses, health, settings |
| Worker | `app/workers/processor.py` + fila Redis LIST |
| Engines | Extração (PyMuPDF + Tesseract), verificação determinística, antifraude |
| Persistência | MySQL via SQLAlchemy; Alembic `001` |
| Storage | Volume privado `STORAGE_ROOT/<tenant>/<yyyy>/<mm>/<doc_id>/` |
| Frontend | React + TanStack Query + rotas protegidas |
| Compose | `api`, `worker`, `frontend`, `db`, `redis`, `migrate` |

**Não implementado (apenas previsto / enum / docs):** confirmação financeira autorizada, PaddleOCR real, scopes de permissão por app, isolamento por `company_id`, rate limit Redis, webhooks activos.

---

## 3. Funcionalidades comprovadamente operacionais

- Bootstrap admin + login JWT; credenciais API com hash SHA-256, create/revoke/rotate
- Upload multipart → 202 → Redis → worker → análise
- Validação por magic bytes (PDF/JPEG/PNG/WEBP); rejeição de ZIP/EXE
- Extração de texto PDF embutido; OCR Tesseract local (sem serviços externos de IA)
- `financial_verification_status` forçado a `PENDING` no motor de verificação
- Isolamento cross-tenant em GET documento (teste existente)
- Dashboard: login, listagens, detalhe, análise, apps, settings

---

## 4. Problemas encontrados (visão geral)

Os problemas detalhados encontram-se nas secções 5–12, classificados como:

| Severidade | Significado |
|------------|-------------|
| **P0** | Crítico: impede qualquer utilização segura |
| **P1** | Alto: deve ser resolvido antes da produção |
| **P2** | Médio: deve ser resolvido antes da expansão |
| **P3** | Baixo: melhoria recomendada |

Para cada problema: ficheiro/localização, evidência, cenário, impacto, correção recomendada e teste necessário.

---

## 5. Vulnerabilidades e riscos — Autenticação e autorização

### P1 — Sem permissões/scopes por aplicação

- **Ficheiro:** `backend/app/security/deps.py`; modelos `Application` / `ApiCredential`
- **Evidência:** App autenticada = `ACTIVE`; sem scopes (upload-only, read-only, etc.)
- **Cenário:** qualquer chave activa tem o mesmo poder na API de documentos
- **Impacto:** privilégio excessivo por credencial
- **Correção:** scopes na credencial + enforcement nos endpoints
- **Teste:** chave `read` não consegue `POST /documents`

### P1 — `ApplicationUpdate.status` sem enum

- **Ficheiro:** `backend/app/schemas/application.py` (linhas ~15–19); `backend/app/api/v1/applications.py` (~110–112)
- **Evidência:** `status: str | None = None` — qualquer string é gravada
- **Cenário:** PATCH com estado arbitrário
- **Impacto:** estado inválido ou reactivação incorrecta
- **Correção:** `Literal` / `Enum` + whitelist
- **Teste:** PATCH com `status=HACKED` → 422

### P2 — Bootstrap token com comparação não constant-time

- **Ficheiro:** `backend/app/api/v1/auth.py` (~linha 39, `!=`)
- **Impacto:** timing side-channel teórico
- **Correção:** `secrets.compare_digest`
- **Teste:** unitário de comparação segura

### P2 — JWT sem `iss`/`aud`; admin sem verificar `tenant.is_active`

- **Ficheiro:** `backend/app/core/security.py`; `get_admin_context` em `deps.py`
- **Impacto:** tokens válidos após tenant desactivado; JWT menos restrito
- **Correção:** claims + check `tenant.is_active`
- **Teste:** login/API com tenant inactivo → 401/403

### P3 — `get_admin_or_app` frágil / pouco usado

- **Ficheiro:** `backend/app/security/deps.py` (~97–107) — `request: Request = None`
- **Evidência:** routers usam `_resolve_reader` manual
- **Impacto:** manutenção confusa; risco de regressão

**Pontos positivos:** hashes de API key; revoke/rotate; GET documento/análise filtra `tenant_id` + `application_id` para apps; admin scoped a `tenant_id`.

**IDOR / BOLA:**

- Cross-tenant leitura: **mitigado** (teste existe)
- Cross-app no mesmo tenant via SHA-256: **P0** (secção 7)
- Enumeração de IDs: 404 genérico — OK

---

## 6. Problemas de processamento documental (upload e storage)

### P1 — Sem protecção contra decompression bombs

- **Ficheiro:** `backend/app/services/file_validation.py` (~98–109); `backend/app/engines/extraction/image_prep.py`
- **Evidência:** `Image.load()` sem limite explícito de pixels; PDF render 200 DPI sem teto de megapixels
- **Cenário:** PNG/PDF crafted → OOM no worker/API
- **Impacto:** DoS por memória
- **Correção:** limites de pixels/dimensão; timeout/memory no render
- **Teste:** imagem com dimensões alegadas enormes / PDF com page box absurdo

### P1 — Ficheiros órfãos no disco

- **Ficheiro:** `backend/app/services/document_service.py` (~72–75 save; ~146–157 IntegrityError → rollback)
- **Evidência:** `storage.save` **antes** do commit; rollback não apaga o ficheiro
- **Impacto:** disco cresce; dados residuais
- **Correção:** gravar após commit, ou compensar delete no except; transacção outbox
- **Teste:** forçar IntegrityError e assert ficheiro ausente/limpo

### P2 — Nome de ficheiro do cliente em `Content-Disposition`

- **Ficheiro:** `backend/app/api/v1/documents.py` (~209–213); campo `original_filename`
- **Impacto:** possível header injection se filename tiver CR/LF
- **Correção:** sanitizar filename (basename, charset seguro)
- **Teste:** upload com filename contendo `\r\nX-Injected: 1`

### P2 — Path traversal defense-in-depth frágil

- **Ficheiro:** `backend/app/services/storage.py` (~58–59, `startswith` sem separador)
- **Evidência:** clássico bypass `/storage` vs `/storage_evil` **se** `stored_path` for manipulável. Hoje o path é gerado pelo servidor → exploração exige DB comprometida
- **Correção:** `Path.is_relative_to(root)`

### P2 — Uploads interrompidos / memória

- **Ficheiro:** `backend/app/api/v1/documents.py` (~52) — `await file.read()` carrega tudo em RAM
- **Impacto:** várias uploads grandes em paralelo → pressão de memória (já há limite 15MB, mas somam)
- **Correção:** streaming para temp + validação; quota por app

**Pontos positivos:** magic bytes; extensão vs conteúdo; max size/pages; storage privado; chmod 600; isolamento por pasta tenant; download autenticado.

**Lacunas de teste:** MIME falso além de exe; bomb; path traversal; filename malicioso; cleanup órfão.

---

## 7. Problemas de isolamento multi-tenant e deduplicação SHA-256

### Regra actual

`UniqueConstraint("tenant_id", "sha256")` em `backend/app/models/document.py` (~25–27).

Em colisão: `IntegrityError` → devolve o documento **existente** (`document_service.py` ~155–157) com HTTP 202 e o **mesmo `id`**.

### P0 — Cross-application no mesmo tenant: fuga de metadados / BOLA parcial

**Cenário:**

1. App SIGESC envia PDF → doc `D1`
2. App HOTEL (mesmo tenant) envia o mesmo PDF
3. API responde 202 com `id=D1`, `sha256`, `status` de SIGESC

- **Evidência:** handler IntegrityError sem filtrar `application_id`; resposta em `documents.py` (~75–83)
- **GET** posterior por HOTEL → 404 (scope app) — **não** consegue ler/analisar, mas já aprendeu existência + ID + estado

**Impacto:**

- Descoberta de que outro produto já enviou o ficheiro
- ID de recurso alheio
- Não permite nova cobrança / `expected_*` no mesmo bytes

### Âmbito correcto recomendado

| Mecanismo | Âmbito |
|-----------|--------|
| Idempotência de request | `(tenant_id, application_id, idempotency_key)` **UNIQUE** |
| Dedup antifraude (alerta) | tenant (ou app) — **alerta**, sem reutilizar row |
| Unicidade de armazenamento | permitir mesmo SHA por app **ou** partilhar blob com nova row de documento por app/cobrança |
| Nunca | devolver `id`/metadados de outra `application_id` |

### Respostas directas

| Pergunta | Resposta |
|----------|----------|
| Duas empresas/tenants enviam o mesmo ficheiro? | **Permitido** (unicidade é por tenant). Sem fuga cross-tenant na API. |
| Uma empresa descobre a outra? | **Entre tenants: não.** Entre apps no mesmo tenant: **sim (metadados).** |
| Associar a cobrança diferente? | **Não** — devolve doc existente sem novos `expected_*`. |
| Risco de análise anterior? | ID da análise não vai no 202; GET está scoped. Risco principal é metadados + impossibilidade de reprocessar. |
| API revela IDs indevidos? | **Sim** — `id` (e status) do doc de outra app no mesmo tenant. |

**Nota:** não existe entidade `company_id` — “empresa” no modelo actual ≈ tenant ou application, não um terceiro nível.

---

## 8. Problemas de worker e Redis

### P1 — Jobs podem ficar presos indefinidamente

- **Ficheiro:** `backend/app/services/queue.py` (processing list); `recover_stale` só no **startup** do worker (`processor.py`)
- **Evidência:** sem TTL / `visibility_timeout` periódico apesar de existir setting `job_visibility_timeout_seconds` em `config.py` **não usado**
- **Impacto:** worker morre a meio → job fica em `processing` até restart
- **Correção:** sweeper por `locked_at` + visibility timeout
- **Teste:** simular crash sem restart e verificar recovery automático

### P1 — `recover_stale` em multi-worker é inseguro

- **Ficheiro:** `backend/app/workers/processor.py` (~38–40); `queue.py` (~75–85)
- **Cenário:** Worker B arranca enquanto Worker A processa → requeue do job activo → processamento duplicado (mitigado parcialmente por idempotência de analysis, mas há race)
- **Correção:** reclaim só se `locked_at` expirado / lock ownership

### P1 — Redis sem AUTH; porta publicada no host

- **Ficheiro:** `docker-compose.yml` (~33–38)
- **Impacto:** quem alcançar a porta host controla a fila
- **Correção:** `requirepass`, bind interno, **não** publicar 6379/6380 em produção

### P2 — Enqueue sem garantia transaccional com DB

Ordem flush → enqueue → commit: se commit falhar após enqueue, mensagem órfã (worker faz ack se job missing — OK, mas ruído). Preferir outbox.

### P2 — Retry bloqueante no worker

- **Ficheiro:** `processor.py` (~84) `time.sleep(backoff)` — bloqueia o loop do worker

### P2 — Redis down no upload

`enqueue` lança excepção → rollback (bom). Sem circuit breaker / mensagem clara 503. Health ready cobre Redis — OK.

**Pontos positivos:** processamento assíncrono real; max attempts; DEAD; skip se SUCCEEDED; queue name dedicado `zpi:document_jobs`.

---

## 9. Problemas financeiros e antifraude

### Confirmação (estado actual)

| Afirmação | Estado no código |
|-----------|------------------|
| OCR não confirma | **Verdadeiro** — verification força `PENDING` (`verification/engine.py` ~133) |
| IA não confirma | **Verdadeiro** — sem IA externa; sem endpoint CONFIRMED |
| Fraud score não confirma | **Verdadeiro** — só `fraud_risk_score` + alerts |
| Análise não põe CONFIRMED | **Verdadeiro** — Payment criado com `status="PENDING"` (`processing.py` ~289) |
| Só fonte autorizada → CONFIRMED | **Parcial** — **não existe** ainda fonte autorizada **nem** API de confirmação; enum `CONFIRMED` existe mas **sem caminho HTTP** que o defina |
| Alterações auditáveis | **Parcial** — upload/login/creds auditados; **não** há auditoria de mudança financeira (porque não há mudança) |
| Origem da confirmação | Campo `confirmation_source` no modelo — **não preenchido por nenhum fluxo** |

### P1 — Sem barreira de domínio contra CONFIRMED

- **Risco futuro:** qualquer código futuro pode fazer `payment.status = "CONFIRMED"` sem gate
- **Correção:** método de domínio único `confirm_from_authorized_source(source, evidence)` + audit obrigatório; proibir update genérico
- **Teste:** assert que nenhum endpoint/API permite CONFIRMED; teste negativo explícito

### P2 — Confusão documental vs financeira na UI

`MATCHED` existe como documentary; frontend mostra `financial_verification_status` (PENDING) — OK, mas labels devem permanecer inequívocas.

**Sem bypass OCR→CONFIRMED encontrado** no código actual.

### OCR e IA (resumo)

| Item | Realidade |
|------|-----------|
| PDF texto embutido | Sim (`pipeline.py`) |
| OCR imagem / PDF sem texto | Tesseract local |
| Orientação | EXIF via Pillow |
| Pré-processamento | CLAHE + denoise |
| Confiança / página / evidence | Sim em `ExtractedField` |
| Campos em falta | Não inventa (teste existe) |
| PaddleOCR | **Stub** — `factory.py` (~15–18) devolve **Tesseract** |
| Envio a IA externa | **Não** — sem HTTP a providers de IA |

### P2 — Robustez OCR limitada

Baixa resolução / deskew avançado / limiar adaptativo incompletos; testes OCR fracos com imagens sintéticas.

---

## 10. Problemas de API, base de dados e frontend

### API

#### P1 — Rate limit in-memory por processo / por IP

- **Ficheiro:** `backend/app/main.py` (~31–51)
- **Problemas:** não partilhado entre réplicas; bypass por IP spoofing atrás de proxy (usa `request.client.host`); `upload_rate_limit_per_minute` em config **nunca aplicado**
- **Correção:** Redis sliding window; chave por API key; respeitar `X-Forwarded-For` só de proxies trustados; limite específico de upload

#### P2 — 429 sem JSON; erros podem vazar detalhe interno de PDF

`FileValidationError` inclui `str(exc)` do PyMuPDF.

#### P3 — Paginação só em listagens admin; sem cursor/ETag

**Pontos positivos:** Pydantic; 202 upload; docs desligados em production; security headers; versionamento `/api/v1`.

### Base de dados

#### P1 — Idempotency key sem UNIQUE

- **Ficheiro:** `backend/app/models/document.py` (~41–42) — só index
- **Impacto:** corrida cria duplicados
- **Correção:** `UniqueConstraint(tenant_id, application_id, idempotency_key)` (nullable-safe)

#### P2 — Pool sem `pool_size` / `max_overflow` explícitos para carga

#### P2 — Sem nível “empresa” sob o tenant

#### P3 — `ilike` em referências pode degradar com volume

**Pontos positivos:** FKs, cascades sensatos, índices de status/sha256, uq analysis/document.

### Frontend

#### P1 — JWT em `localStorage` (XSS → roubo de sessão)

- **Ficheiro:** `frontend/src/auth.tsx`; `frontend/src/api/client.ts`
- **Correção:** httpOnly cookie (BFF) ou pelo menos endurecer CSP

#### P2 — 401 em requests não força logout/redirect global

Só o `me()` inicial limpa token. Queries mid-session podem falhar sem UX de re-login.

#### P2 — Dados bancários extraídos mostrados em claro no dashboard

Esperado para admin, mas falta masking parcial (contas).

**Pontos positivos:** rotas protegidas; não há botão “confirmar pagamento”; ficheiro via fetch autenticado.

---

## 11. Problemas de deployment

### P1 — MySQL e Redis ports no host (`0.0.0.0`)

Compose publica 3307/6380. Em servidor partilhado isto é superfície de ataque se o firewall do host não restringir.

- **Correção:** não publicar em prod; só rede Docker interna; se admin local, bind `127.0.0.1`

### P1 — Defaults fracos (`zpi` / `zpiroot`) e Redis sem password

### P2 — `deploy.resources` ignorado sem Swarm/compatível

### P2 — Imagens não pinned por digest

### P3 — Documentação `ip_forward` / `DOCKER-USER ACCEPT`

**Sobre a nota de rede:** trata-se de um **sintoma de host** (iptables-nft/legacy). **Não** deve ser regra global cega em produção partilhada. Avaliar: (1) causa real do drop bridge; (2) regras mínimas só na chain Docker; (3) nunca `ACCEPT` irrestrito sem análise do firewall existente dos outros produtos.

**Pontos positivos:** USER non-root na API/worker; healthchecks; volumes nomeados; rede `zpi_net`; exemplo Nginx **não** auto-aplicado.

---

## 12. Testes existentes e respetivas lacunas

| Cenário | Coberto? |
|---------|----------|
| Cross-tenant GET | Sim |
| Cross-app mesmo tenant (SHA / IDOR) | **Não** |
| Upload malicioso EXE/ZIP | Sim |
| MIME/extensão mismatch | Sim |
| Oversized | Sim (unit) |
| Dedup SHA | Parcial (mesmo app) |
| Reprocessamento idempotente | Sim |
| Redis indisponível | **Não** |
| Worker crash / stuck job | **Não** |
| API key inválida | Implícito |
| API key revogada em request | **Não** (só status revoke) |
| Rate limit | **Não** |
| Acesso indevido a análise cross-app | **Não** |
| Impedir CONFIRMED sem fonte | **Não** (negativo) |
| Decompression bomb | **Não** |
| Bootstrap timing / tenant inactive | **Não** |

---

## 13. Plano de correções priorizado

> Este plano **não foi implementado** nesta fase. Aguarda aprovação.

### Sprint A — Bloqueadores de segurança (P0/P1)

1. Corrigir dedup SHA: nunca devolver doc de outra `application_id`; redesign unicidade + idempotência
2. UNIQUE `(tenant, app, idempotency_key)`
3. Cleanup de orphan files
4. Redis AUTH + não expor DB/Redis publicamente; secrets fortes obrigatórios
5. Visibility timeout / sweeper de jobs
6. Rate limit Redis + upload limit efectivo
7. Testes: cross-app SHA, key revogada, CONFIRMED impossível via API

### Sprint B — Endurecimento (P1/P2)

8. Image/PDF bomb limits
9. Sanitização de filename
10. `is_relative_to` no storage
11. Enum status aplicação; scopes
12. Domínio `confirm_payment` + audit (mesmo sem integração financeira ainda)
13. Multi-worker safe reclaim
14. Frontend: tratamento global 401; masking contas

### Sprint C — Produção operacional (P2/P3)

15. Pool DB / métricas / alertas fila
16. Pin digests; bind 127.0.0.1
17. CSP; compare_digest bootstrap
18. Documentar runbook de rede Docker **sem** regras globais

---

## 14. Critérios de aceitação para a Fase 2 (implementação pós-aprovação)

A Fase 2 de **implementação** só deve fechar quando:

1. Cross-app no mesmo tenant **não** recebe `id`/metadados de doc alheio (teste automatizado)
2. Idempotência e dedup têm âmbitos distintos e documentados
3. Jobs interrompidos recuperam por TTL sem duplicar análises
4. Redis autenticado; MySQL/Redis não expostos além do necessário
5. Rate limit partilhado e limite de upload activo
6. Nenhum endpoint permite `CONFIRMED` / `PaymentStatus.CONFIRMED` sem fonte autorizada (teste negativo)
7. Orphan files inexistentes após falha de commit
8. Suite de segurança cobre as lacunas listadas na secção 12
9. Relatório de re-auditoria confirma P0=0 e P1 acordados mitigados

---

## Conclusão

A base é sólida e a regra financeira `PENDING` está correcta no código actual, mas o sistema **não** está pronto para produção multi-produto sem corrigir sobretudo:

1. Deduplicação cross-app (P0)
2. Higiene de storage / fila
3. Exposição e hardening de infra (Redis/MySQL/secrets/rate limit)

**Próximo passo:** aprovação deste relatório e do plano de correções antes de qualquer implementação.

---

## Remediação Sprint A1 (implementada)

A vulnerabilidade **P0 — deduplicação SHA-256 cross-application** foi corrigida na
Sprint A1. Ver:

- `docs/ARCHITECTURE.md`
- `docs/DATABASE.md`
- `docs/API_CONTRACT.md`
- `docs/SECURITY.md`
- Migration Alembic `002_document_idempotency_scope.py`
