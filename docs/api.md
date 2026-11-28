# руководство по API

API использует базовый путь `/api/v1`. HTTP-схемы доступны в `/openapi.json`
и интерактивной справке `/docs` запущенного приложения.

## клиенты

| клиент | действующие возможности backend | планируемая интеграция |
|---|---|---|
| публичный frontend | REST для чтения, аккаунтов, публикации, модерации профиля и загрузки по claim. Realtime при включении | браузерный интерфейс, обработка состояния загрузки и рендеринг производных |
| Telegram-бот | внутренние подготовка и публикация стикера, обработка `video_note` | доверенный адаптер Telegram с привязкой аккаунта и публикацией видеокружков |
| Telegram Mini App | общие REST-контракты и условный Realtime | интерфейс Mini App, серверная проверка Telegram-данных и привязка к аккаунту движка |

Публикация стикеров и видеокружков предназначена только для доверенного
Telegram-адаптера. Frontend и Mini App могут читать готовые производные через
публичные URL. Mini App может передавать публикацию таких вложений будущему
адаптеру. До его реализации Telegram-идентификация и публикация в канале
Telegram недоступны. Действующий auth API использует учётные записи движка.
Для браузерных клиентов ориентируйся на общий origin интерфейса и API.

## служебные маршруты

```text
GET /health
GET /ready
```

`/health` сообщает состояние процесса и окружение. `/ready` выполняет запрос к
PostgreSQL и `PING` к Redis. Минимальный административный интерфейс доступен по
`GET /admin`.

## публичное чтение

```text
GET /api/v1/boards
GET /api/v1/boards/{slug}
GET /api/v1/boards/{slug}/threads?limit=30&cursor=...
GET /api/v1/threads/{thread_id}?limit=100&cursor=...
GET /api/v1/profiles/{handle}
GET, HEAD /media/{public_key}/preview
GET, HEAD /media/{public_key}/display
GET, HEAD /media/{public_key}/content
```

Для тредов:

- `limit` от 1 до 100
- значение по умолчанию `30`
- ответ содержит `items` и `next_cursor`
- порядок: закреплённые выше, затем `bumped_at` и `id` по убыванию

Для постов:

- `limit` от 1 до 100
- значение по умолчанию `100`
- ответ содержит `thread`, `op`, `replies`, `next_cursor`
- первый запрос отдаёт OP и последние ответы
- старые ответы подгружаются через `next_cursor`
- `cursor` создаёт сервер, его нельзя собирать или менять вручную
- неверный cursor возвращает `422 {"detail":"invalid cursor"}`
- у доски есть `canonical_url`, у треда - `canonical_url`, у каждого поста -
  `thread_canonical_url`; ссылки используют slug/handle и board-local номер
- canonical URL предназначены для будущего frontend. REST-маршруты используют
  технические `thread_id` и `post_id`

Каталог `/api/v1/boards` показывает только публичные доски. Профиль читается
по handle без `@`. `GET /boards` и `GET /boards/{slug}` под `/api/v1` возвращают
точные `thread_count`, `post_count` и `active_post_count`. Окно активности по
умолчанию 24 часа и настраивается от 1 до 168 часов.

## публичная публикация

```text
POST /api/v1/boards/{slug}/threads
POST /api/v1/threads/{thread_id}/posts
POST /api/v1/boards/{slug}/posting-claims
POST /api/v1/boards/{slug}/media
DELETE /api/v1/threads/{thread_id}
DELETE /api/v1/posts/{post_id}
```

Новый тред требует `body` и создаёт тред с первым постом в одной транзакции

Пример треда:

```json
{
  "subject": "заголовок",
  "author_name": "",
  "body": "первый пост",
  "deletion_password": "только для анонима"
}
```

Пример ответа:

```json
{
  "author_name": "",
  "body": "ответ >>123",
  "deletion_password": "только для анонима"
}
```

Публикации проверяют IP-ban и anti-spam. Лимиты хранятся в настройках сайта

Перед записью `ThreadsService` проверяет policy доски. `anyone` допускает
анонима, `authenticated` требует аккаунт, `owner_only` разрешает публикацию
владельцу профиля. Владелец своей profile-доски и staff имеют override.
Отказы возвращают `401 authentication_required` и `403 posting_forbidden`.

Вошедший пользователь не передаёт deletion password: публикация получает внутренний
`author_user_id`, который API не раскрывает. Аноним без deletion password получает
`422` с кодом `deletion_password_required`.

## posting claims и self-delete

`POST /boards/{slug}/posting-claims` возвращает только одноразовый opaque token,
время истечения и лимит вложений. Token хранится в базе как hash. Claim выдаётся
на одну доску с привязкой к аккаунту, если заявитель вошёл в систему; срок по
умолчанию 30 минут, диапазон настройки 1–120 минут. Claim можно использовать для
треда или ответа с полями:

```json
{
  "posting_claim_token": "opaque token",
  "media_ids": [1, 2]
}
```

При `media_ids` claim обязателен. Media должны быть `ready`, принадлежать тому же
claim и доске. Ошибки claim: `posting_claim_required`, `posting_claim_invalid`,
`posting_claim_forbidden`, `posting_claim_media_invalid`.

`POST /boards/{slug}/media` принимает `multipart/form-data`: `posting_claim_token`
и `file`. Доступны JPEG, PNG, static WebP, GIF, animated WebP, MP3, M4A/AAC,
OGG/Opus voice и MP4 с одной дорожкой H.264 и необязательной AAC. Сервер проверяет
содержимое файла, пишет его потоково в закрытый quarantine и возвращает
`id`, `size`, `mime_type`, `media_kind`, `processing_state: "queued"`
и `created_at`. Worker повторяет проверку и переводит запись в `ready` после
создания всех требуемых производных файлов. Публичного маршрута для опроса
состояния worker нет. Попытка прикрепить ещё не готовое медиа возвращает
`403 posting_claim_media_invalid`.

Коды media: `unsupported_media_type`, `media_file_too_large`,
`media_post_too_large`, `media_count_exceeded`, `invalid_media`,
`media_upload_disabled`, `media_rate_limited`, `media_processing_unavailable`.
Превышение байтового лимита возвращает `413`, rate limit загрузки — `429`.
При заполнении общей квоты, достижении свободного резерва или исчерпании
слотов multipart upload возвращает `503 media_storage_full`. Этот статус
также применяется, пока реестр хранилища не привязан к тому.
Предел файла из окружения по умолчанию 20 МиБ, оператор может поднять его до
100 МиБ. Исходник и место для worker резервируются до `201`.
После физической очистки место возвращается в квоту.
При истечении времени чтения тела upload возвращает `408 media_upload_timeout`.
Отсутствующий бинарник обязательного этапа медиаобработки может вернуть
`503 media_processing_unavailable`.

После ready attach `PostSummary.media` содержит `media_kind`, `preview_url`,
`display_url`, `content_url`, `mime_type`, `is_animation` и `duration_seconds`.
URL использует opaque key. У изображений есть `display_url` и статичный
`preview_url`, у audio/voice есть `content_url`, у video есть `content_url`
и статичный `preview_url`. `mime_type` описывает выдаваемый формат.
Неприменимые поля URL равны `null`.
`GET` и `HEAD /media/{key}/preview|display|content` проверяют ready state,
attach, видимость доски, поста и треда. Для неизвестного, queued, failed, hidden,
deleted или detached media всегда возвращается `404`. Успешный ответ FastAPI
передаёт `X-Accel-Redirect` и `nosniff`. Файл читает Nginx. Стикеры, видео,
его превью и ответы `404` выдаются с `Cache-Control: no-store`.
Изображения, audio и voice используют `public, max-age=31536000, immutable`.
После модерации новый запрос к серверу закрывается, а закешированные копии
изображений и аудио могут оставаться у клиента.

Nginx принимает redirect во внутреннем `/_imageboard_media/` location.
У оригиналов и quarantine отсутствуют HTTP URL. Ответ загрузки содержит `id`
для привязки вложения, а публичный ответ поста содержит URL с opaque key
и обходится без `media.id` и путей storage.

GIF и animated WebP получают этот delivery путь только после worker. Для audio/voice
доступен только `/media/{key}/content` после canonical FFmpeg transcode. Для audio
максимум 30 минут и два канала, для voice 10 минут и ровно один канал, sample rate
не выше 48 kHz. Статическое изображение ограничено 12 000 px на сторону и
20 000 000 пикселей. Для GIF и animation действуют пределы 4_096 px по стороне кадра,
8_000_000 пикселей на кадр, 300 кадров, 30 секунд и 100_000_000 суммарно
декодированных пикселей. Для video предел 120 секунд, 1920×1080 или 1080×1920,
30 кадров/с и 3 600 видеопакетов. Worker выдаёт MP4 H.264/yuv420p, AAC-LC на
48 кГц при наличии звука и статичный WebP. `duration_seconds` в ответе поста
получено из готового MP4, с округлением вверх. Nginx обслуживает Range для `content_url`
и отвечает `206` на допустимый диапазон. Общие лимиты по умолчанию 20 MiB
на входной файл, 200 MiB на пост и 10 вложений.

Квадратный MP4 из публичной формы получает `media_kind: "video"`. Готовый
`video_note` нельзя прикрепить через публичный claim. Воркер поддерживает
внутренний тип `video_note` с квадратным кадром до 640×640, пределом 60 секунд,
30 кадров/с и 1 800 видеопакетов для будущего Telegram-бота.

`sticker` доступен для подготовки и публикации через внутренние сервисы.
Через публичный upload тот же WebP получает `media_kind: "image"`. Публичный
ответ с внутренним claim получает `403 posting_claim_media_invalid`. Попытка
открыть тред таким claim получает `422 sticker_cannot_start_thread`.
Текст для будущего бота — «Стикер можно отправить только в качестве ответа
в существующем треде».

Доверенный адаптер вызывает `MediaUploadService.stage_sticker` со связанным
аккаунтом, ID существующего треда и байтами статического WebP, TGS или WebM. Для
WebP допустимо до 512 КиБ с длинной стороной ровно 512 px. Для TGS допустим
один gzip-поток до 64 КиБ, до 1 МиБ распакованного JSON, холст 512×512 px,
до 3 секунд и до 60 кадров/с. Движок принимает ограниченное подмножество
векторного Lottie. После `ready` адаптер передаёт ID медиа,
тред, аккаунт и token в `PostingClaimsService.publish_sticker`. Метод создаёт
один ответ с пустым текстом и одним вложением. В публичном чтении у вложения
`media_kind: "sticker"`, статический WebP с сохранённым альфа-каналом находится
по `display_url`. Для TGS `is_animation` равно `true`, `preview_url` ведёт
на статичный прозрачный WebP, `content_url` на канонический gzip с MIME
`application/x-tgsticker`. Длительность округлена вверх в `duration_seconds`.
Для WebM действуют те же поля с `mime_type: "video/webm"`. WebM содержит
одну дорожку VP9 без звука, до 256 КиБ, 3 секунд, 30 кадров/с и 90 кадров
с длинной стороной ровно 512 px. `content_url` ведёт на канонический WebM
с сохранённым альфа-каналом при его наличии. Nginx обрабатывает один Range
и возвращает `206` или `416`. `preview_url` ведёт на статичный WebP первого
кадра канонического файла. Оба URL выдают `Cache-Control: no-store` и
закрываются после скрытия или удаления.
Публичная форма загрузки отклоняет WebM с `415 unsupported_media_type`
и отклоняет TGS даже с обычным claim. Поля анимации и MIME позволяют
будущему клиенту выбрать циклическое воспроизведение.

Запрещённые контейнеры и неподдерживаемый кодек MP4 получают
`415 unsupported_media_type`. Повреждённые кандидаты, случайные байты и
превышение технического лимита получают `422 invalid_media`. Ошибка полного
декодирования оставляет запись в очереди retry/failed. `NoopMediaScanner`
пропускает файлы без антивирусной проверки. Интерфейс `MediaScanner` сохранён,
ClamAV отложен. Изоляция worker и лимиты ресурсов сохраняются. Для эксплуатации
нужно настроить выделенный том и провести проверку квот и фоновой очистки.
Prometheus и Grafana отложены.

Self-delete маршруты принимают JSON body, а не token в URL. Аноним передаёт
`deletion_password`; account использует session cookie и CSRF header. Стабильные
коды: `self_delete_forbidden`, `opening_post_requires_thread_delete`,
`deletion_password_rate_limited`.

## аккаунты, сессии и staff

```text
POST /api/v1/auth/login
POST /api/v1/auth/register
POST /api/v1/auth/logout
GET /api/v1/auth/me
```

Роли:

```text
owner > admin > moderator > user
```

- moderator - модерация тредов, постов и IP-ban
- admin - управление досками
- owner - изменение глобальных настроек сайта
- user - обычная учётная запись с личной доской `/@handle`

`POST /api/v1/auth/register` создаёт обычный аккаунт и profile-доску одной
транзакцией. Handle уникален без учёта регистра и неизменяем. Начальная policy
профиля — `owner_only` для тредов и `authenticated` для ответов. Вход доступен
обычным аккаунтам и staff. Он выдаёт HttpOnly session cookie и читаемую cookie
`csrf_token`. Передавай её в заголовке `X-CSRF-Token` при выходе, изменениях через
административные и profile-маршруты и self-delete по аккаунту.
Используй `GET /api/v1/auth/me` для проверки сессии. В production cookie
выдаются с `Secure`.

| Методы | Путь | Доступ и действие |
|---|---|---|
| `PATCH` | `/api/v1/profiles/{handle}` | владелец профиля или staff, имя, описание, правила и policy |
| `PATCH`, `DELETE` | `/api/v1/profiles/{handle}/threads/{thread_id}` | владелец профиля или staff, `is_sticky`, `is_locked`, `is_hidden` и удаление |
| `PATCH`, `DELETE` | `/api/v1/profiles/{handle}/posts/{post_id}` | владелец профиля или staff, `is_hidden` и удаление не-OP |
| `GET` | `/api/v1/admin/boards` | moderator и выше, включая неактивные доски |
| `POST` | `/api/v1/admin/boards` | admin, owner |
| `PATCH`, `DELETE` | `/api/v1/admin/boards/{slug}` | admin, owner |
| `PATCH`, `DELETE` | `/api/v1/admin/threads/{thread_id}` | moderator и выше, заголовок, `is_sticky`, `is_locked`, `is_archived` и удаление |
| `DELETE` | `/api/v1/admin/posts/{post_id}` | moderator и выше, для OP возвращается `409` |
| `GET`, `PUT` | `/api/v1/admin/settings` | owner |
| `GET`, `POST` | `/api/v1/admin/ip_bans` | moderator и выше |
| `DELETE` | `/api/v1/admin/ip_bans/{ip}` | moderator и выше |

Удаление и предусмотренные действия модерации пишут запись `moderation_log`
в одной транзакции с изменением. Маршруты профиля изменяют состояние публикаций,
текст постов через них не редактируется.

Панель читает видимый контент через публичные маршруты с курсорами. Для
действий вне выдачи можно указать известный внутренний ID треда или ответа.
Медиапереопределения доски наследуют пропущенные поля, `media_overrides: {}`
сбрасывает все переопределения.

`PUT /api/v1/admin/settings` принимает полный
`SiteSettings`. Для изменений оформления доступны темы `dark` и `light`,
а также цвета `--accent-color`, `--surface-color` и `--text-color` в формате
`#RRGGBB`. Изменение путей к логотипу, favicon и фону возвращает `422`.
Сохранённые ранее значения можно переносить в запросе без изменений.

## ошибки

Ответ приложения обычно содержит `detail`. Бизнес-ошибка может вернуть объект
с `code` и необязательным `message`, другие ошибки возвращают строку, а ошибки
валидации запроса FastAPI возвращают список. Обрабатывай HTTP-статус и
документированный `detail.code`, если он есть. Reverse proxy может вернуть
другой формат тела, например при превышении его лимита загрузки.

| статус | типичные случаи |
|---|---|
| 401 | требуется действующая сессия, включая `authentication_required` |
| 403 | отказ роли, CSRF, политики доски, действительности операции с media или IP-ban |
| 404 | ресурс отсутствует или недоступен для чтения |
| 408 | истёк срок чтения тела загрузки |
| 409 | конфликт, включая попытку удаления OP через маршрут поста |
| 413 | превышен лимит размера файла, вложений или тела запроса |
| 415 | неподдерживаемый тип медиа |
| 422 | схема запроса, курсор или бизнес-валидация |
| 429 | rate limit |
| 503 | резервное копирование, недоступность зависимости или отказ загрузки по состоянию хранилища |

### запись во время резервного копирования

Доски, треды и готовые медиа доступны для чтения. Новые запросы на изменение,
включая создание claim, загрузку, публикацию и операции с сессиями, получают
`503` с кодом `detail.code` и сообщением `detail.message`.

```json
{
  "detail": {
    "code": "maintenance_read_only",
    "message": "Выполняется резервное копирование. Попробуйте позже"
  }
}
```

- Frontend и Mini App показывают сообщение и сохраняют введённый текст до
  подтверждённого успеха. Позволь пользователю повторить отправку позже. Если
  claim истёк, создай новый и повтори загрузку вложений перед публикацией.
- Telegram-бот показывает понятное сообщение об ожидании. Привязывай ответ о
  публикации к подтверждённому результату и предложи повторить действие позже.
- Для `maintenance_read_only` операция отклонена до обработки запроса. Операция,
  допущенная до начала режима, может успеть завершиться. При сетевом обрыве
  сначала сверь доступное состояние через REST и избегай дублирования публикации.

## realtime

`/api/v1/ws` выключен по умолчанию. При включении требуется точное совпадение
`Origin` с allowlist и проверяется предъявленная session cookie. Аноним может
подписаться на публично видимые ресурсы. Область `board:<slug>` использует slug,
`thread:<id>` использует внутренний ID треда.

| направление | сообщение |
|---|---|
| клиент → сервер | `{"type":"subscribe","scope":"board:news"}` или `unsubscribe` с областью |
| сервер → клиент | `subscribed`, `unsubscribed`, `changed` или `unavailable` с полем `scope` |
| сервер → клиент | `error` с полем `detail`, например `subscription rejected` |
| сервер → клиент → сервер | `ping` от сервера и `pong` с тем же `nonce` от клиента |

После `subscribed`, в том числе после переподключения с задержкой, сверяй
состояние через REST. Уведомления содержат область, могут повторяться и
приходить в другом порядке. Объединяй `changed` в повторное чтение, а если
событие пришло во время запроса, перечитай ещё раз. После `unavailable`
подписка снята сервером. Сверь видимость через REST и убери данные при `404`.
При недоступности Redis сервер может закрыть соединение с `1013`.
С включённым Realtime REST остаётся источником состояния и после сбоя.
Параметры WSS и серверные лимиты описаны в
[руководстве по эксплуатации](production.md#realtime).

## намеренно выключено

Отключённые маршруты:

```text
/api/v1/media
```

Загрузка остаётся привязанной к доске и claim.
