# fastmile-rebooter

Сервис для автоматической ежедневной перезагрузки роутера Nokia FastMile (в т.ч. 5G Gateway 3.1) через Web‑интерфейс (`http://192.168.1.1`).

- Python 3.12, зависимости через Poetry
- Работает с прошивками, где используются пути `*_web_app.cgi` и без `web_` (фолбэк)
- Надёжные таймауты/ретраи, понятные логи
- Умеет запускаться разово или по расписанию раз в сутки

> Внимание: не размещайте в публичных местах реальные логины/пароли. В примерах ниже используются плейсхолдеры.

## Как это работает (коротко)

1. `GET /login_web_app.cgi?nonce` — получаем `nonce` и `randomKey`.
2. Вычисляем хэш-ответ по схеме Nokia: `sha256("{user}:{lower(password)}")->base64`, затем `sha256 + base64url_escape` c `nonce`. Отправляем форму на `POST /login_web_app.cgi`.
3. Сервер возвращает `sid` (cookie) и `token` (CSRF). Мы выставляем cookie `sid`.
4. Команда ребута: `POST /reboot_web_app.cgi` с телом `csrf_token=<token>` и cookie `sid`.
5. На некоторых сборках используются альтернативы `login_app.cgi`/`reboot_app.cgi` — клиент сам попробует оба варианта.

Подтверждено статикой из WebUI (см. `router_js/main-es2015...js`): присутсвуют `getnonce`, 
`login_web_app.cgi`, `reboot_web_app.cgi`, поля формы `userhash / RandomKeyhash / response / nonce / enckey / enciv`,
а также использование `csrf_token` и хранения `sid`.

## Структура

- `app/fastmile_service.py` — клиент/сервис (логин, ребут, планировщик)
- `Dockerfile` — образ на базе `python:3.12-slim` + Poetry
- `pyproject.toml` — зависимости (runtime и dev)
- `tests/test_login_reboot.py` — минимальный мок‑тест happy‑path

## Переменные окружения

- `FASTMILE_HOST` — IP/хост роутера (по умолчанию `192.168.1.1`)
- `FASTMILE_USERNAME` — имя пользователя (обязательно)
- `FASTMILE_PASSWORD` — пароль (или используйте `FASTMILE_PASSWORD_FILE`)
- `FASTMILE_PASSWORD_FILE` — путь к файлу с паролем (альтернатива `FASTMILE_PASSWORD`)
- `REBOOT_AT` — время ежедневного ребута, формат `HH:MM` (по умолчанию `04:00`), время контейнера
- `RETRY_COUNT` — число повторов при ошибках (по умолчанию `3`)
- `RETRY_BACKOFF_SEC` — задержка между повторами (по умолчанию `2`)
- `LOG_LEVEL` — уровень логов (`INFO` по умолчанию)
- `TZ` — таймзона контейнера (например, `Europe/Moscow`)

Примечание по совместимости: клиент пытается вычислять первичный хэш и с `password.lower()`, и с исходным паролем — это повышает совместимость между версиями прошивок.

## Быстрый старт (Docker)

Собрать образ:

```bash
docker build -t fastmile-rebooter:latest .
```

Разовая проверка (сделает reboot сразу и выйдет):

```bash
docker run --rm \
  -e FASTMILE_HOST=192.168.1.1 \
  -e FASTMILE_USERNAME=<user> \
  -e FASTMILE_PASSWORD='<password>' \
  fastmile-rebooter:latest --once
```

Дэймон (каждый день в 04:00 по `TZ` контейнера):

```bash
docker run -d --name fastmile-rebooter \
  -e TZ=Europe/Moscow \
  -e REBOOT_AT=04:00 \
  -e FASTMILE_HOST=192.168.1.1 \
  -e FASTMILE_USERNAME=<user> \
  -e FASTMILE_PASSWORD='<password>' \
  --restart=always \
  fastmile-rebooter:latest
```

Передача пароля через файл‑секрет:

```bash
echo -n '<password>' > fastmile.pass

docker run -d --name fastmile-rebooter \
  -e FASTMILE_HOST=192.168.1.1 \
  -e FASTMILE_USERNAME=<user> \
  -e FASTMILE_PASSWORD_FILE=/run/secrets/fastmile.pass \
  -v $(pwd)/fastmile.pass:/run/secrets/fastmile.pass:ro \
  --restart=always \
  fastmile-rebooter:latest
```

## Локальный запуск (Poetry)

Требуется Python 3.12.

```bash
poetry install
```

Разовая перезагрузка:

```bash
FASTMILE_HOST=192.168.1.1 \
FASTMILE_USERNAME=<user> \
FASTMILE_PASSWORD='<password>' \
poetry run python app/fastmile_service.py --once
```

Фоновый сервис (ежедневно):

```bash
TZ=Europe/Moscow REBOOT_AT=04:00 \
FASTMILE_HOST=192.168.1.1 \
FASTMILE_USERNAME=<user> \
FASTMILE_PASSWORD='<password>' \
poetry run python app/fastmile_service.py
```

## Тесты

```bash
poetry run pytest -q
```

Тест использует простые моки для имитации ответа роутера и проверяет проход по «счастливому пути».

## Диагностика и советы

- Проверьте доступность `http://<FASTMILE_HOST>/` из контейнера/хоста.
- Если авторизация не проходит, включите расширенные логи: `LOG_LEVEL=DEBUG`.
- На некоторых прошивках endpoints могут отличаться; клиент уже пробует и `*_web_app.cgi`, и без `web_`.
- Убедитесь, что время контейнера соответствует ожидаемому (переменная `TZ`).

## Безопасность

- Не храните пароль в открытом виде в репозитории/CI‑логах. Используйте `FASTMILE_PASSWORD_FILE` или секреты CI.
- Ограничьте доступ к хосту роутера из контейнера только необходимыми сетями.

## Отказ от ответственности

Этот инструмент автоматизирует действия, доступные из веб‑интерфейса роутера (кнопка «Reboot»). Используйте на свой риск. Убедитесь, что автоматическая перезагрузка соответствует вашим требованиям/SLAs.

