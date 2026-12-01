# Fase 1 — Notas de implementação e problemas encontrados

## Entrega

Fundação funcional completa do ZPI com API FastAPI, worker Redis, MySQL 8.4,
dashboard React e Docker Compose (portas host não conflituosas).

## Verificações executadas

- `pytest`: 32 passed
- `ruff check app tests`: clean
- `mypy app`: clean
- `npm run build` (frontend): OK
- `docker compose build` + `up`: OK
- Migração Alembic `001`: OK
- Smoke E2E (`scripts/e2e_smoke.py`): upload → worker → analysis com
  `financial_verification_status=PENDING`

## Problemas encontrados / limitações

1. **Rede Docker no ambiente de CI/agent**: com `iptables-nft` + resíduos
   `iptables-legacy`, o tráfego container↔container pode falhar até
   `ip_forward=1` e regra `DOCKER-USER ACCEPT`. Documentado em
   `DEPLOY_UBUNTU.md`.
2. **`CORS_ORIGINS` como lista JSON**: pydantic-settings tenta JSON para
   `list[...]`; a configuração usa string CSV (`cors_origins`) +
   propriedade `cors_origin_list`.
3. **Emails `.local`**: `EmailStr` rejeita domínios reserved; testes usam
   `@example.com`.
4. **OCR em imagens sintéticas**: Tesseract pode extrair pouco texto de PNGs
   gerados com fontes default; PDFs com texto embutido são o caminho principal
   coberto. Teste OCR é skip se o binário Tesseract não existir.
5. **PaddleOCR**: factory preparada; implementação activa é Tesseract para
   manter a imagem leve e estável. Paddle pode ser activado depois com
   dependência opcional.
6. **Confirmação financeira**: intencionalmente sempre `PENDING` nesta fase —
   não existe fonte financeira autorizada ligada.
7. **Rate limit**: middleware in-memory por processo (adequado à fase 1;
   substituível por Redis).
8. **Unicidade SHA-256 por tenant**: um segundo upload idêntico devolve o
   documento existente (idempotência por hash), em vez de criar análise
   duplicada.

## Estrutura final

Ver `README.md`.
