import pytest
from pydantic import ValidationError

from app.core.site_settings import SiteInfoSettings


@pytest.mark.parametrize("url", [
    "https://t.me/example", "https://t.me/+invite", "https://t.me/example/123",
])
def test_telegram_allowed(url: str) -> None:
    assert SiteInfoSettings(telegram_url=url).telegram_url == url


@pytest.mark.parametrize("url", [
    "http://t.me/a", "https://example.com/a", "javascript:alert(1)", "data:text/html,x",
    "https://a@t.me/x", "https://t.me:443/x", "https://t.me/", "https://t.me/x\n",
    "https://t.me/x?redirect=evil", "https://t.me/%2f", "https://t.me/../x",
])
def test_telegram_rejected(url: str) -> None:
    with pytest.raises(ValidationError):
        SiteInfoSettings(telegram_url=url)
