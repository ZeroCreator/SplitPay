# Развёртывание в Docker

## Первый запуск

1. Скопируйте проект в `<project-directory>` на сервере и перейдите в каталог.
2. Создайте `.env` из `.env.example` и укажите адрес и порт сервера в `SPLITPAY_BIND_ADDRESS` и `SPLITPAY_PORT`.
3. Для локального запуска оставьте `SPLITPAY_AUTH_REQUIRED=false` и используйте только основной Compose-файл. Для публичного запуска задайте `SPLITPAY_AUTH_REQUIRED=true` и заполните параметры OIDC, включая разрешённый адрес возврата `https://<your-domain>/oauth2/callback`. Новый cookie secret можно записать в `.env`, не выводя его в терминал:

   ```sh
   sed -i "s|^OAUTH2_PROXY_COOKIE_SECRET=.*|OAUTH2_PROXY_COOKIE_SECRET=$(openssl rand -base64 32 | tr -- '+/' '-_')|" .env
   ```

4. Ограничьте доступ к `.env` и передайте его на сервер защищённым способом. Например:

   ```sh
   chmod 600 .env
   scp <project-directory>/.env <ssh-user>@<server-host>:<project-directory>/.env
   ```

   После передачи на сервере повторно установите права `600` на `.env`.

5. Запустите приложение:

   ```sh
   docker compose --env-file .env -f compose.yaml -f compose.gateway.yaml up -d --build
   ```

6. Проверьте состояние контейнера:

   ```sh
   docker compose --env-file .env -f compose.yaml -f compose.gateway.yaml ps
   docker compose --env-file .env -f compose.yaml -f compose.gateway.yaml logs -f
   ```

Оба Compose-файла используют один `.env`. OAuth-параметры передаются только контейнеру шлюза; контейнер приложения получает только настройки SplitPay.

## Обновление и данные

Получите новый код через `git pull --ff-only` и повторите команду запуска с обоими Compose-файлами. Для уже работающего сервера перенесите в `.env` подготовленный OIDC-конфиг до запуска новой Compose-конфигурации. После успешного входа удалите старый `oauth2-proxy.env`, если он остался от прежнего развёртывания.

Каталог `data` проекта подключён к контейнеру; база остаётся в нём между пересборками и пересозданием контейнера.

Путь `SPLITPAY_DATABASE_PATH` указывает на файл внутри контейнера. Файл `<project-directory>/data/splitpay.sqlite3` на сервере соответствует этому пути, поэтому его можно переносить и резервировать обычными файловыми средствами.

Не добавляйте `.env` в Git: файл содержит секреты. Образ собирается из кода и lock-файла.
