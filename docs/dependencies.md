# зависимости backend

Используй Python 3.14. `pyproject.toml` задаёт минимальные версии проекта,
группу `dev` и сборщик Hatchling. `requirements.lock` содержит точные версии
и хеши для приложения и группы `dev`, включая транзитивные зависимости.

| пакет | назначение |
|---|---|
| FastAPI | HTTP API, схемы OpenAPI и внедрение зависимостей. Pydantic валидирует данные, Starlette обслуживает ASGI и WebSocket |
| pydantic-settings | чтение и проверка окружения и `.env` |
| Uvicorn с `standard` | ASGI-сервер с транспортом WebSocket и перезагрузкой при разработке |
| asyncpg | пул, транзакции и SQL-запросы к PostgreSQL |
| redis | rate limit, пробуждение worker и Realtime Pub/Sub |
| bcrypt | хеширование паролей аккаунтов и анонимного удаления |
| Pillow | декодирование изображений и создание производных WebP |
| python-multipart | разбор формы загрузки вложений |
| HTTPX, pytest | HTTP-клиент и запуск тестов |
| Ruff, MyPy | статические проверки стиля и типов |
| pip-tools | генерация lock-файла при изменении зависимостей |

Pydantic и Starlette входят в зафиксированный набор через стек FastAPI.
Пакет `websockets`, который использует сервер и тестовый клиент, приходит
через `uvicorn[standard]`. Hatchling ставится в изолированную среду сборки по
`[build-system]` из `pyproject.toml`. Команда с `--no-deps` оставляет уже
установленные зависимости приложения на версиях из lock-файла.

## установка

Создай виртуальное окружение на целевой машине из корня репозитория.

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r requirements.lock
python -m pip install --no-deps -e .
```

Измени lock-файл только при изменении набора зависимостей или согласованном
обновлении версии. Для генерации открой среду Python 3.14 с `pip-tools` из
текущего lock-файла и проверь diff после команды.

```bash
pip-compile --extra=dev --generate-hashes --output-file=requirements.lock --strip-extras pyproject.toml
```

## системные зависимости

PostgreSQL хранит контент, сессии и очереди, Redis обслуживает ограничения и
Realtime. Для полного медиацикла нужны FFmpeg, FFprobe и librlottie. На Linux
ограничения процессов используют `/usr/bin/prlimit` из `util-linux`. Nginx
выдаёт готовые производные и проксирует WebSocket. Для бэкапов требуются
совместимые с сервером PostgreSQL утилиты `psql`, `pg_dump` и `pg_restore`.
Порядок настройки и проверенные платформы описаны в
[руководстве по эксплуатации](production.md).
