"""проверка локальной страницы управления"""

import base64
from importlib.resources import files

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.admin_ui import SHARED_THEME
from app.main import app


@pytest.mark.anyio
async def test_admin_page_is_available_without_api_schema() -> None:
    """страница управления доступна, а её api остаётся отдельным"""

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/admin")

    assert response.status_code == 200
    assert "Управление" in response.text
    assert "csrf_token" in response.text
    assert "Создать доску" in response.text
    assert "Сохранить изменения" in response.text
    assert "Модерация" in response.text
    assert "IP-баны" in response.text
    assert "Предпросмотр оформления" in response.text
    assert "Резервное копирование" in response.text
    assert SHARED_THEME.read_text(encoding="utf-8") in response.text
    assert 'id="admin-theme"' in response.text
    assert "imageboard.theme" in response.text
    assert "/* общая тема */" not in response.text
    assert response.text.count("<link") == 1
    # панель открывается со своей иконкой даже без файлов сайта
    icon = files("app.api").joinpath("ui/admin.svg").read_bytes()
    encoded = base64.b64encode(icon).decode("ascii")
    assert f'<link id="site-favicon" rel="icon" href="data:image/svg+xml;base64,{encoded}"' in (
        response.text
    )
    assert "<script src=" not in response.text
    assert 'ImageboardLocale' in response.text
    assert '{{l10n:' not in response.text
    assert 'stranitsa_ne_naydena' not in response.text
