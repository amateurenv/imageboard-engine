"""страница для локального управления api"""

import base64
import html
import json
import re
from importlib.resources import files
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(tags=["admin-ui"])
ADMIN_TEMPLATE = Path(__file__).with_name("admin.html").read_text(encoding="utf-8")
SHARED_THEME = files("app.api").joinpath("theme.css")
ADMIN_PAGE = ADMIN_TEMPLATE.replace("/* общая тема */", SHARED_THEME.read_text(encoding="utf-8"))
ADMIN_PAGE = ADMIN_PAGE.replace(
    "/* общая логика темы */", files("app.api").joinpath("theme.js").read_text(encoding="utf-8")
)
UI = files('app.api').joinpath('ui')
# у панели своя иконка, сайт может заменить её в настройках
ADMIN_PAGE = ADMIN_PAGE.replace(
    '{{builtin_favicon}}',
    base64.b64encode(UI.joinpath('admin.svg').read_bytes()).decode('ascii'),
)
ADMIN_PAGE = ADMIN_PAGE.replace(
    '/* редактор шапки */', UI.joinpath('banner-editor.css').read_text(encoding='utf-8'),
).replace(
    '/* логика редактора шапки */', UI.joinpath('banner-editor.js').read_text(encoding='utf-8'),
)
LOCALES = json.loads(UI.joinpath('locales/registry.json').read_text(encoding='utf-8'))
if any(not re.fullmatch(r'[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*', code) for code in LOCALES):
    raise ValueError('invalid registered locale')
DICTIONARIES = {
    code: {
        part: json.loads(UI.joinpath('locales/' + code + '/' + part + '.json').read_text(
            encoding='utf-8'
        )) for part in ('common', 'errors', 'admin')
    }
    for code in LOCALES
}
RU = DICTIONARIES['ru']
LOCALE_SCRIPT = (
    'globalThis.ImageboardDictionaries='
    + json.dumps(DICTIONARIES, ensure_ascii=False).replace('<', '\\u003c') + ';\n'
    + UI.joinpath('locale.js').read_text(encoding='utf-8')
    + '\nglobalThis.uiText=(key, params)=>Object.assign('
    'new String(ImageboardLocale.text(key, params)), {localeKey:key, localeParams:params,'
    '[Symbol.toPrimitive]:()=>ImageboardLocale.text(key, params)});'
)
ADMIN_PAGE = ADMIN_PAGE.replace('<body>', '<script>' + LOCALE_SCRIPT + '</script><body>')


def locale_label(match: re.Match[str]) -> str:
    value: Any = RU
    for part in match.group(1).split('.'):
        value = value[part]
    if match.group(1) == 'admin.imageboard_upravlenie':
        return html.escape(value)
    return '<!--l10n:' + match.group(1) + '-->' + html.escape(value)


ADMIN_PAGE = re.sub(r'\{\{l10n:([a-z0-9_.]+)\}\}', locale_label, ADMIN_PAGE)


@router.get("/admin", include_in_schema=False, response_class=HTMLResponse)
async def admin_page() -> HTMLResponse:
    """отдать статичную страницу управления"""

    return HTMLResponse(ADMIN_PAGE)
