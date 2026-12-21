"""загрузка настроек сайта из postgresql"""

import json
from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from typing import Protocol

from asyncpg import Pool

from app.core.site_settings import (
    AppearanceSettings,
    BackupSettings,
    SiteSettings,
    get_default_site_settings,
)

SETTINGS_WRITE_LOCK = 639650


# строка с key и value, которую возвращает postgresql
class SiteSettingsRow(Protocol):
    def __getitem__(self, key: str) -> str: ...


# загрузчику нужен только асинхронный fetch
class SiteSettingsLoadPool(Protocol):
    async def fetch(self, query: str) -> Sequence[SiteSettingsRow]: ...


class SiteSettingsSaveConnection(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[None]: ...

    async def execute(self, query: str, *args: object) -> str: ...


class SiteSettingsSavePool(Protocol):
    def acquire(self) -> AbstractAsyncContextManager[SiteSettingsSaveConnection]: ...


async def load_site_settings(pool: SiteSettingsLoadPool) -> SiteSettings:
    """загрузить настройки сайта и проверить их"""

    # берём все группы настроек одним запросом
    rows = await pool.fetch(
        """
        SELECT key, value
        FROM site_settings
        ORDER BY key
        """
    )

    # начинаем с настроек из python
    settings_data = get_default_site_settings().model_dump()

    for row in rows:
        # asyncpg отдаёт jsonb как текст, json.loads превращает его в dict
        settings_data[row["key"]] = json.loads(row["value"])

    return SiteSettings.model_validate(settings_data)


async def load_backup_settings(pool: Pool) -> BackupSettings:
    """прочитать переопределение из общей базы для любого процесса api"""

    value = await pool.fetchval("SELECT value FROM site_settings WHERE key = $1", "backup")
    return BackupSettings.model_validate_json(value) if value is not None else BackupSettings()


async def load_appearance(pool: Pool) -> AppearanceSettings:
    value = await pool.fetchval("SELECT value FROM site_settings WHERE key='appearance'")
    return (
        AppearanceSettings.model_validate_json(value) if value is not None else AppearanceSettings()
    )


async def save_site_settings(
    pool: SiteSettingsSavePool, settings: SiteSettings, actor_id: int | None = None,
) -> None:
    """сохранить все группы настроек в postgresql"""

    # запрос старого клиента без группы backup сохраняет текущее расписание
    excluded = set() if "backup" in settings.model_fields_set else {"backup"}
    async with pool.acquire() as connection:
        async with connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock($1)", SETTINGS_WRITE_LOCK)
            for key, value in settings.model_dump(exclude=excluded).items():
                if key == "statistics":
                    value = (settings.statistics.model_dump(exclude_unset=True)
                             if "statistics" in settings.model_fields_set else {})
                if key == "popular":
                    value = (settings.popular.model_dump(exclude_unset=True)
                             if "popular" in settings.model_fields_set else {})
                await connection.execute(
                    """
                    INSERT INTO site_settings (key, value)
                    VALUES ($1, $2::jsonb)
                    ON CONFLICT (key) DO UPDATE
                    SET value = CASE WHEN EXCLUDED.key = 'appearance' THEN EXCLUDED.value ||
                        jsonb_build_object('logo_path', site_settings.value->'logo_path',
                                           'favicon_path', site_settings.value->'favicon_path')
                        WHEN EXCLUDED.key = 'statistics' THEN site_settings.value || EXCLUDED.value
                        WHEN EXCLUDED.key = 'popular' THEN site_settings.value || EXCLUDED.value
                        ELSE EXCLUDED.value END,
                        updated_at = now()
                    """,
                    key,
                    json.dumps(value, ensure_ascii=False),
                )
            if actor_id is not None:
                await connection.execute(
                    "INSERT INTO moderation_log (actor_id, action, target_type, target_id) "
                    "VALUES ($1, 'update_site_settings', 'site', 0)", actor_id,
                )
