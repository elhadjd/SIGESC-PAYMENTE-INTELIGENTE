# Instalação local — ZYVO Payment Intelligence

## Requisitos

- Docker Engine 24+ e Docker Compose v2
- (Opcional para desenvolvimento) Python 3.12+, Node.js 20+, Tesseract OCR

Portas predefinidas (evitam colisão com 80/443/3306/6379):

| Serviço   | Porta host |
|-----------|------------|
| Frontend  | 18080      |
| API       | 18100      |
| MySQL     | 3307       |
| Redis     | 6380       |

## Arranque com Docker Compose

```bash
cp .env.example .env
# Editar SECRET_KEY e BOOTSTRAP_ADMIN_TOKEN

docker compose up -d --build
docker compose --profile tools run --rm migrate
```

Abrir o dashboard: http://127.0.0.1:18080

Criar o primeiro administrador:

```bash
curl -s -X POST http://127.0.0.1:18100/api/v1/auth/bootstrap \
  -H 'Content-Type: application/json' \
  -d '{
    "bootstrap_token": "<BOOTSTRAP_ADMIN_TOKEN>",
    "tenant_name": "ZYVO",
    "tenant_slug": "zyvo",
    "email": "admin@example.com",
    "full_name": "Admin ZPI",
    "password": "escolha-uma-password-forte"
  }'
```

## Desenvolvimento sem containers da API

1. Subir apenas MySQL e Redis: `docker compose up -d db redis`
2. Backend:

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
export DATABASE_URL=mysql+pymysql://zpi:zpi@127.0.0.1:3307/zpi?charset=utf8mb4
export REDIS_URL=redis://127.0.0.1:6380/0
export STORAGE_ROOT=./storage
alembic upgrade head
uvicorn app.main:app --reload --port 8100
# noutro terminal:
python -m app.workers.processor
```

3. Frontend:

```bash
cd frontend
npm install
npm run dev
```

## Testes

```bash
cd backend
pip install -r requirements.txt
pytest -q
ruff check app tests
mypy app
```

```bash
cd frontend
npm run build
npm run lint
```
