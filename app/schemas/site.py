"""публичный список полей не зависит от расширения административных настроек"""

from pydantic import BaseModel

from app.core.site_settings import InformationSection


class PublicAppearance(BaseModel):
    active_theme: str
    style_vars: dict[str, str]


class PublicSiteSettings(BaseModel):
    popular_enabled: bool = True
    popular_limit: int = 6
    logo_url: str | None = None
    favicon_url: str | None = None
    title: str
    description: str
    rules: str
    information: str
    sections: list[InformationSection]
    telegram_visible: bool
    telegram_text: str
    telegram_url: str
    appearance: PublicAppearance
