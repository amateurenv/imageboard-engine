"""административные маршруты для настроек сайта"""

import re

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.dependencies import (
    OwnerUserDependency,
    PostgresPoolDependency,
    StaffServiceDependency,
    require_csrf,
)
from app.core.site_settings import AppearanceSettings, SiteSettings
from app.core.site_settings_repository import load_appearance, load_backup_settings
from app.repositories.popular import popular_configuration

router = APIRouter(
    prefix="/admin/settings",
    tags=["admin-settings"],
)

ADMIN_THEMES = {"dark", "light"}
ADMIN_COLORS = {"--accent-color", "--surface-color", "--text-color"}
HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def validate_appearance(
    settings: SiteSettings, current: SiteSettings,
    paths: dict[str, str | None] | None = None,
    current_appearance: AppearanceSettings | None = None,
) -> None:
    """проверить изменённые значения оформления и сохранить старые настройки"""

    appearance = settings.appearance
    previous = current_appearance or current.appearance
    if (
        appearance.active_theme != previous.active_theme
        and appearance.active_theme not in ADMIN_THEMES
    ):
        raise HTTPException(status_code=422, detail="invalid_appearance_theme")

    for name, value in appearance.style_vars.items():
        if value == previous.style_vars.get(name):
            continue
        if name not in ADMIN_COLORS or HEX_COLOR.fullmatch(value) is None:
            raise HTTPException(status_code=422, detail="invalid_appearance_color")

    if any(
        getattr(appearance, field) not in {
            getattr(previous, field), getattr(current.appearance, field),
            (paths or {}).get(field, getattr(previous, field))
        }
        for field in ("logo_path", "favicon_path", "background_path")
    ):
        raise HTTPException(status_code=422, detail="appearance_paths_read_only")


@router.get("", response_model=SiteSettings)
async def get_settings(
    request: Request,
    owner_user: OwnerUserDependency,
    pool: PostgresPoolDependency,
) -> SiteSettings:
    """текущие настройки сайта"""

    settings: SiteSettings = request.app.state.site_settings
    appearance = await load_appearance(pool)
    async with pool.acquire() as connection:
        popular, statistics = await popular_configuration(connection)
    return settings.model_copy(update={
        "backup": await load_backup_settings(pool), "appearance": appearance,
        "statistics": statistics, "popular": popular,
    })


@router.put("", response_model=SiteSettings, dependencies=[Depends(require_csrf)])
async def update_settings(
    request: Request,
    settings: SiteSettings,
    staff_service: StaffServiceDependency,
    owner_user: OwnerUserDependency,
    pool: PostgresPoolDependency,
) -> SiteSettings:
    """сохранить настройки в базу и обновить память приложения"""

    validate_appearance(
        settings, request.app.state.site_settings, current_appearance=await load_appearance(pool)
    )
    backup = settings.backup
    if "backup" not in settings.model_fields_set:
        backup = await load_backup_settings(pool)
    # старый клиент не должен очищать ещё неизвестные ему информационные поля
    current = request.app.state.site_settings.site
    for field in ("information", "sections", "telegram_visible", "telegram_text", "telegram_url"):
        if field not in settings.site.model_fields_set:
            setattr(settings.site, field, getattr(current, field))
    await staff_service.save_settings(settings, owner_user.id)
    async with pool.acquire() as connection:
        settings.popular, settings.statistics = await popular_configuration(connection)
    settings.backup = backup

    # в памяти приложения обновляем проверенные настройки
    request.app.state.site_settings = settings

    return settings
