# ZYVO Payment Intelligence (ZPI)

Plataforma central de inteligência financeira para receção, extração, verificação e
análise de risco de comprovativos de pagamento. Expõe uma **API REST** independente
para integração com SIGESC, SIGESC-CLINIC, HOTEL, ZYVO Business e outros produtos.

> Fase 1 — Fundação funcional: autenticação, aplicações, upload assíncrono, OCR modular,
> verificação determinística, antifraude inicial, dashboard administrativo React.

## Estrutura

```
backend/          FastAPI + SQLAlchemy + Alembic + worker Redis
frontend/         React + TypeScript + Vite (consola admin)
nginx/            Exemplo de integração com proxy reverso existente
docs/             Instalação, deployment Ubuntu, API, variáveis
docker-compose.yml
```

## Arranque rápido

```bash
cp .env.example .env   # definir SECRET_KEY e BOOTSTRAP_ADMIN_TOKEN
docker compose up -d --build
docker compose --profile tools run --rm migrate
```

- Dashboard: http://127.0.0.1:18080  
- API: http://127.0.0.1:18100/api/v1/health/live  
- OpenAPI (dev): http://127.0.0.1:18100/api/docs  

Documentação: [`docs/INSTALL_LOCAL.md`](docs/INSTALL_LOCAL.md) · [`docs/DEPLOY_UBUNTU.md`](docs/DEPLOY_UBUNTU.md) · [`docs/API.md`](docs/API.md) · [`docs/ENVIRONMENT.md`](docs/ENVIRONMENT.md)

## Princípios de segurança (fase 1)

- Credenciais de API com hash; chave completa mostrada **uma vez**
- Uploads validados por assinatura mágica (não confiar no cliente)
- OCR/análise **nunca** síncronos na API
- Confirmação financeira permanece `PENDING` até fonte financeira autorizada
- Isolamento multi-tenant desde a primeira versão
- Ficheiros apenas em volume privado com download autenticado

## Testes

```bash
cd backend && pip install -r requirements.txt && pytest -q
cd frontend && npm ci && npm run build
```
