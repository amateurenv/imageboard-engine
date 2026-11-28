# Imageboard Engine

Настраиваемый движок имиджборды на Python и FastAPI

## Статус

Это локальный backend-прототип. В `main3` есть публикации и модерация,
медиаобработка до WebM-видеостикеров, Realtime и миграции `001`–`026`.
В этой ветке также проверены шаблоны Nginx и systemd, расписание бэкапа
и режим чтения во время копирования. Приёмка целевого контура описана в
[плане развёртывания](docs/production.md).

WebSocket `/api/v1/ws` выключен по умолчанию. Для локальной проверки включи
`REALTIME_ENABLED=true` и задай точные browser origins через
`REALTIME_ALLOWED_ORIGINS`. [Протокол Realtime](docs/api.md#realtime).

## Что уже есть

- FastAPI-приложение и интерактивная документация `/docs`
- `/health` для проверки запуска и `/ready` для проверки PostgreSQL и Redis
- PostgreSQL и Redis, подключаемые через `.env`
- SQL-миграции с учётом уже применённых файлов и проверкой контрольных сумм
- настройки сайта в PostgreSQL с проверкой через Pydantic
- публичное чтение досок, тредов и постов с cursor pagination
- единая identity-модель: обычный пользователь и staff используют `users` и
  одну сессионную схему
- регистрация пользователя с созданием личной profile-доски в одной транзакции
- profile URL `/@handle` и canonical URL тредов `/slug/number` или
  `/@handle/number`, без технического id треда
- board-local `thread_number`, выдаваемый атомарно через PostgreSQL
- policy публикаций `owner_only`, `authenticated`, `anyone` в service-слое
- точные счётчики тредов и постов на доске, включая активность за последние 24 часа
- основа для staff-аккаунтов, сессий и ролей owner/admin/moderator
- административные маршруты с разделением прав доступа
- защита публикаций от простого спама через Redis
- unit-тесты и HTTP-интеграционные тесты, которые запускаются при заданных
  `TEST_DATABASE_URL` и `TEST_REDIS_URL`
- Ruff, MyPy и проверка запуска с PostgreSQL/Redis
- cookie-сессии и CSRF-защита административных изменений, модерации и настроек
  профиля, self-delete по аккаунту и выхода
- owner-модерация profile-досок: pin, lock, hide и delete с moderation log
- self-delete анонимных и account-публикаций без раскрытия автора
- posting claims для атомарной привязки готовых media к будущему треду или ответу
- публичная загрузка JPEG, PNG, WebP и GIF по claim в закрытый quarantine
- worker создаёт безопасный WebP display и статичный WebP preview через server-side re-encode
- выдача только ready derivatives через FastAPI-проверку и internal Nginx
- audio MP3/M4A/AAC и voice OGG/Opus через private quarantine и canonical transcoding
- видео MP4/H.264 с AAC или без звука, статичный WebP preview и HTTP Range через Nginx
- внутренняя обработка `video_note` и внутренние ответы со статическим WebP,
  TGS или WebM-стикером
- защита от потерянных частичных обновлений досок и тредов
- ограничение bcrypt-пароля 72 UTF-8 байтами и контролируемый `409` для повторного IP-ban
- команды очистки истёкших сессий, claims и файлов
- GitHub Actions с Ruff, MyPy и pytest при push и pull request

## Что пока не следует считать готовым

- управление profile-доской доступно через API, публичного интерфейса нет
- страница `/admin` управляет досками, модерацией, IP-банами и настройками
  через существующее API
- Nginx, systemd и резервное копирование подготовлены как шаблоны для Ubuntu
  24.04 и Debian 13. Приёмка целевого окружения впереди
- для Telegram-публикации видеокружков и стикеров нужен адаптер с привязкой аккаунта
- эксплуатационная проверка медиа и realtime в целевом окружении и публичный
  frontend остаются в плане

## Стек

Python 3.14+, FastAPI, PostgreSQL, Redis, asyncpg, Pydantic, pytest и Ruff

## Структура

```text
app/
  api/            http-маршруты и зависимости
  core/           настройки, подключения и общие вещи
  repositories/   SQL-запросы к postgresql
  schemas/        формы запросов и ответов API
  services/       правила работы движка
  ws/             менеджер подписок и redis consumer
deploy/           шаблоны nginx, systemd и резервного копирования
migrations/       SQL-миграции
scripts/          служебные скрипты
tests/            автоматические проверки
```

Основной поток запроса проходит от маршрута через сервис и репозиторий к
PostgreSQL. Сервис отвечает за policy и транзакцию. PostgreSQL хранит сессии,
контент и очередь медиа, Redis обслуживает rate limit и будит worker.

## Локальный запуск

Нужны Python 3.14, PostgreSQL и Redis. Проверенный Linux-стек использует
Ubuntu 24.04, PostgreSQL 16 и Redis 7. Для полного медиацикла установи FFmpeg
с FFprobe, `librlottie0-1`, `util-linux` и Nginx. Требования к кодекам и
выдаче перечислены в [инструкции по развёртыванию](docs/production.md).

```bash
git clone https://github.com/amateurenv/imageboard-engine.git
cd imageboard-engine
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r requirements.lock
python -m pip install --no-deps -e .
```

Создай локальную базу и роль. Пароль ниже - только пример, для своего окружения
используй другой

```sql
CREATE ROLE imageboard_app WITH LOGIN PASSWORD 'change-me';
CREATE DATABASE imageboard_dev OWNER imageboard_app;
```

Скопируй пример настроек, укажи реальный пароль в `.env` и примени миграции

```bash
cp .env.example .env
python -m scripts.migrate
python -m scripts.inventory_media_storage
```

Запусти приложение

```bash
uvicorn app.main:app --reload
```

После запуска доступны:

- http://127.0.0.1:8000/docs - документация API
- http://127.0.0.1:8000/health - приложение запущено
- http://127.0.0.1:8000/ready - PostgreSQL и Redis отвечают
- http://127.0.0.1:8000/api/v1/boards - список активных досок

## Клиенты API

REST, сессии и права, курсоры, загрузка по claim и защищённая выдача медиа
описаны в [руководстве по API](docs/api.md). Там же описаны планы интеграции
публичного frontend, Telegram-бота и Telegram Mini App.

## Проверки

Во время разработки запускай целевые тесты. Перед коммитом выполни полный
набор проверок один раз с выделенными тестовыми PostgreSQL и Redis:

```bash
ruff check .
mypy app scripts
pytest  # включает интеграционные тесты при заданных TEST_DATABASE_URL и TEST_REDIS_URL
git diff --check
```

HTTP integration tests никогда не берут `DATABASE_URL` или `REDIS_URL` приложения.
Для них нужны отдельные пустые сервисы и только явные переменные окружения:

```bash
export TEST_DATABASE_URL='postgresql://imageboard_app:password@127.0.0.1:5432/imageboard_test'
export TEST_REDIS_URL='redis://127.0.0.1:6379/15'
```

Не указывай здесь development или production базу: suite создаёт и удаляет
отдельную PostgreSQL schema и очищает свои Redis rate-limit ключи

Для полного локального прогона скопируй `.env.test.example` в `.env.test`,
укажи отдельные тестовые сервисы и передай переменные в оболочку:

```bash
set -a
source .env.test
set +a
pytest
```

Зависимости закреплены в `requirements.lock` вместе с хешами. Для чистого
окружения установи их так:

```bash
python -m pip install --require-hashes -r requirements.lock
python -m pip install --no-deps -e .
```

После изменения `pyproject.toml` обнови lock-файл той же версией `pip-tools`:

```bash
pip-compile --strip-extras --extra dev --generate-hashes --output-file requirements.lock pyproject.toml
```

Для очистки истёкших сессий, claims и файлов по расписанию запускай:

```bash
python -m scripts.cleanup_sessions
python -m scripts.cleanup_posting_claims
python -m scripts.cleanup_media_files
```

После входа сервер устанавливает читаемую cookie `csrf_token`. Передавай её
в `X-CSRF-Token` при изменениях через административные и profile-маршруты,
self-delete по аккаунту и выходе.

На финальном ревью WebM в WSL Ubuntu 24.04 с Python 3.14.10 и FFmpeg 6.1.1
прошли Ruff, MyPy по 85 файлам и `git diff --check`. Полный pytest дал 222
прошедших теста, отдельный integration-прогон — 24. Повтор через Nginx 1.24
подтвердил GET/HEAD, Range `206` и `416`, заголовки и `404` после модерации.

На этапе Realtime в WSL с PostgreSQL, Redis и Nginx прошли Ruff, MyPy
по 92 файлам и проверка diff. Полный pytest дал 233 успешных теста, включая
перезапуск Redis и рассылку через Nginx с двумя процессами Uvicorn,
24 WebSocket-клиентами и 20 параллельными REST-чтениями.

## Realtime

Протокол подписок и восстановление через REST описаны в
[руководстве по API](docs/api.md#realtime). Порядок включения и проверки WSS
описан в [руководстве по эксплуатации](docs/production.md#realtime).

## Администрирование и эксплуатация

Расширенная панель управления доступна на `main3` с коммита `0379677`
по адресу `/admin`. Moderator просматривает доски,
модерирует треды и ответы и управляет IP-банами. Admin также создаёт, меняет
и удаляет доски и настраивает их медиаполитику. Owner дополнительно меняет
настройки сайта, глобальную медиаполитику, встроенную тему и цвета с
предпросмотром. Сервер проверяет роль и CSRF при изменениях.

В `deploy/` есть шаблоны HTTPS/WSS, systemd-сервисов API и worker,
таймеров фоновой очистки, мониторинга и ежедневного бэкапа PostgreSQL и медиа.
Бэкап запланирован на 05:00 по часовому поясу сервера. Owner может изменить
время из `/admin`, а оператор может задать базовое время через `BACKUP_TIME`.
Во время бэкапа чтение доступно. Новые запросы записи получают
`503 maintenance_read_only`, начатые операции завершаются перед копированием.
Снимки диска, квоты, очередей и ошибок пишутся в journald. Цели восстановления,
порядок настройки и условия запуска описаны в
[руководстве по эксплуатации](docs/production.md).

## Миграции

Текущая схема включает `026_realtime_outbox`. Применяй миграции через
`python -m scripts.migrate`. Структура базы и начальные настройки меняются
новыми файлами в `migrations/`. Мигратор проверяет контрольные суммы ранее
применённых файлов и останавливается, если они изменились.

## Ближайший план

1. Применить шаблоны в изолированном целевом окружении и принять HTTPS,
   квоты, выдачу, worker, очистку, бэкап, восстановление и оповещения.
2. Проверить WSS на целевом Nginx под ожидаемой нагрузкой и при отказе Redis.
3. Сверить [условия публичного запуска](docs/production.md#условия-публичного-запуска).

Публичный frontend, Telegram и Mini App, стикерпаки и CDN остаются отдельными этапами.

## Принципы

- клиенту не доверяем
- SQL-запросы передают значения только параметрами
- API отдаёт только явно разрешённые поля
- секреты не хранятся в Git
- опасные системные настройки остаются вне веб-админки
