# SplitPay

## Запуск

1. Установите зависимости командой `uv sync`.
2. Скопируйте `.env.example` в `.env` и задайте `SPLITPAY_DATABASE_PATH`. Для локального запуска оставьте `SPLITPAY_AUTH_REQUIRED=false`. Публичный вход выполняется через `oauth2-proxy`; в `.env` хранятся три значения OAuth-клиента, а адрес OIDC-провайдера и callback заданы в `compose.gateway.yaml`.
3. Запустите приложение из каталога проекта:

```sh
uv run --env-file .env -- python -m uvicorn app.main:app --host <bind-address> --port <port>
```

Приложение создаёт базу данных при первом запуске. Для сохранения данных при переносе или обновлении приложения резервируйте файл SQLite вместе с его файлами `-wal` и `-shm`, если они присутствуют. Останавливайте приложение перед копированием.


## Production

Выполняйте команду в каталоге проекта. На сервере должен быть настроен `.env`.

```sh
docker compose --env-file .env -f compose.yaml -f compose.gateway.yaml up -d --build
```
