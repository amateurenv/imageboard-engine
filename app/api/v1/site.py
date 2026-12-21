"""публичная проекция настроек без внутренних путей и политик"""

import re

from fastapi import APIRouter

from app.api.dependencies import PostgresPoolDependency, SiteSettingsDependency
from app.core.site_settings_repository import load_appearance
from app.repositories.popular import popular_configuration
from app.schemas.site import PublicAppearance, PublicSiteSettings
from app.services.branding import branding_url

router = APIRouter()


@router.get("/site/settings", response_model=PublicSiteSettings)
async def public_settings(
    settings: SiteSettingsDependency, pool: PostgresPoolDependency,
) -> PublicSiteSettings:
    appearance = await load_appearance(pool)
    async with pool.acquire() as connection:
        popular, _statistics = await popular_configuration(connection)
    site = settings.site
    return PublicSiteSettings(
        popular_enabled=popular.enabled, popular_limit=popular.limit,
        logo_url=branding_url(appearance.logo_path),
        favicon_url=branding_url(appearance.favicon_path),
        title=site.title, description=site.description, rules=site.rules,
        information=site.information, sections=site.sections,
        telegram_visible=site.telegram_visible, telegram_text=site.telegram_text,
        telegram_url=site.telegram_url,
        appearance=PublicAppearance(
            active_theme=appearance.active_theme
            if appearance.active_theme in {"light", "dark"} else "dark",
            style_vars={key: value for key, value in appearance.style_vars.items()
                        if key in {"--accent-color", "--surface-color", "--text-color"}
                        and re.fullmatch(r"#[0-9a-fA-F]{6}", value)},
        ),
    )
