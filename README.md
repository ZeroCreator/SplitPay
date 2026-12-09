# SplitPay

## Production

Выполняйте команды в каталоге проекта. На сервере должен быть настроен `.env`.

```sh
git pull --ff-only
docker compose --env-file .env -f compose.yaml -f compose.gateway.yaml up -d --build
```

Проверить контейнеры и посмотреть журналы:

```sh
docker compose --env-file .env -f compose.yaml -f compose.gateway.yaml ps
docker compose --env-file .env -f compose.yaml -f compose.gateway.yaml logs -f
```
