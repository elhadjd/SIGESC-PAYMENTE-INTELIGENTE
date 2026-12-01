# Variáveis de ambiente

Ver também `.env.example` na raiz.

| Variável | Obrigatória | Descrição |
|----------|-------------|-----------|
| `SECRET_KEY` | Sim | Segredo JWT / crypto |
| `BOOTSTRAP_ADMIN_TOKEN` | Sim (bootstrap) | Token one-time para criar o 1.º admin |
| `DATABASE_URL` | Sim | SQLAlchemy URL (MySQL 8.4) |
| `REDIS_URL` | Sim | Redis da fila de documentos |
| `STORAGE_ROOT` | Sim | Diretório privado de ficheiros |
| `APP_ENV` | Não | `development` / `production` / `test` |
| `OCR_ENGINE` | Não | `tesseract` (default) |
| `OCR_LANGUAGES` | Não | ex. `por+eng` |
| `MAX_UPLOAD_BYTES` | Não | Default 15 MB |
| `MAX_PDF_PAGES` | Não | Default 20 |
| `CORS_ORIGINS` | Não | Lista separada por vírgulas |
| `QUEUE_NAME` | Não | Nome da lista Redis |
| `JOB_MAX_RETRIES` | Não | Retries do worker |
| `RATE_LIMIT_PER_MINUTE` | Não | Limite HTTP simples |
| `ZPI_API_PORT` | Não | Porta host da API (default 18100) |
| `ZPI_FRONTEND_PORT` | Não | Porta host do UI (default 18080) |
| `ZPI_MYSQL_PORT` | Não | Porta host MySQL (default 3307) |
| `ZPI_REDIS_PORT` | Não | Porta host Redis (default 6380) |

Nunca commitar `.env` com segredos reais.
