# Deployment Ubuntu — ZYVO Payment Intelligence

Este guia assume um servidor Ubuntu que **já alojá outros produtos**. O ZPI não assume
disponibilidade das portas 80, 443, 3306 ou 6379 e **não altera** a configuração Nginx
existente automaticamente.

## 1. Preparação

```bash
sudo mkdir -p /opt/zpi
sudo chown $USER:$USER /opt/zpi
cd /opt/zpi
# clonar / copiar o repositório
cp .env.example .env
chmod 600 .env
```

Editar `.env`:

- `SECRET_KEY` — string aleatória longa
- `BOOTSTRAP_ADMIN_TOKEN` — token de uso único
- `MYSQL_*` / passwords fortes
- Portas host (`ZPI_*_PORT`) livres no servidor

## 2. Subir a stack

```bash
docker compose pull || true
docker compose up -d --build
docker compose --profile tools run --rm migrate
docker compose ps
curl -fsS http://127.0.0.1:${ZPI_API_PORT:-18100}/api/v1/health/ready
```

Se `/health/ready` devolver 503 com MySQL/Redis “healthy” mas a API sem conseguir
ligar aos serviços, confirme `net.ipv4.ip_forward=1` e que o encadeamento Docker
não bloqueia tráfego bridge-to-bridge (em alguns hosts: `iptables -I DOCKER-USER -j ACCEPT`).
Isto é um problema de rede do host, não da aplicação ZPI.

## 3. Integração com Nginx existente

Copiar e adaptar o exemplo:

`nginx/zpi-upstream.example.conf`

Recomendações:

- Preferir um subdomínio dedicado (`zpi.example.com`)
- Terminar TLS no Nginx do host
- Fazer proxy para `127.0.0.1:18080` (frontend) e/ou `127.0.0.1:18100` (API)
- Definir `client_max_body_size 20m` para uploads
- **Não** expor MySQL/Redis publicamente; as portas host são apenas para administração local

Após editar a config do host:

```bash
sudo nginx -t && sudo systemctl reload nginx
```

## 4. Bootstrap administrativo

Executar **uma vez** o endpoint `/api/v1/auth/bootstrap` com o token configurado.
Depois remova ou rode `BOOTSTRAP_ADMIN_TOKEN` no `.env` e reinicie a API.

## 5. Volumes e backups

Volumes Docker:

- `zpi_mysql_data` — base de dados
- `zpi_redis_data` — fila / AOF
- `zpi_storage` — comprovativos (privado)

Faça backup periódico de MySQL e do volume de storage. Os ficheiros **não** estão em diretórios web públicos.

## 6. Atualização

```bash
git pull
docker compose up -d --build
docker compose --profile tools run --rm migrate
```

## 7. Limites de recursos

Os limites de CPU/memória estão parametrizados via `.env` (`ZPI_*_CPU_LIMIT`, `ZPI_*_MEM_LIMIT`).
Ajuste conforme a carga de OCR no worker.
