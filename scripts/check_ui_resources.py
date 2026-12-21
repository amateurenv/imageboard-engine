"""проверить доверенные словари до сборки без подключения к рабочим сервисам"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'app/api/ui/locales'
PARTS = ('common', 'errors', 'admin')


def flatten(value: object, prefix: str = '') -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError('dictionary must be an object')
    result: dict[str, str] = {}
    for key, item in value.items():
        name = prefix + '.' + key if prefix else key
        if isinstance(item, str):
            result[name] = item
        elif isinstance(item, dict):
            result.update(flatten(item, name))
        else:
            raise ValueError('invalid dictionary value: ' + name)
    return result


def check() -> int:
    locales = json.loads((ROOT / 'registry.json').read_text(encoding='utf-8'))
    if not isinstance(locales, list) or 'ru' not in locales or len(set(locales)) != len(locales):
        raise ValueError('invalid locale registry')
    count = 0
    for part in PARTS:
        base = flatten(json.loads((ROOT / 'ru' / (part + '.json')).read_text(encoding='utf-8')))
        template = flatten(json.loads(
            (ROOT / 'template' / (part + '.json')).read_text(encoding='utf-8')
        ))
        if base.keys() != template.keys() or any(template.values()):
            raise ValueError('invalid template: ' + part)
        count += len(base)
        for locale in locales:
            if not isinstance(locale, str) or not re.fullmatch(
                r'[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*', locale
            ):
                raise ValueError('invalid locale identifier')
            values = flatten(json.loads(
                (ROOT / locale / (part + '.json')).read_text(encoding='utf-8')
            ))
            if values.keys() != base.keys():
                raise ValueError('invalid translation keys: ' + locale + '/' + part)
            for key, value in values.items():
                if not value.strip() or sorted(re.findall(r'\{(\w+)\}', value)) != sorted(
                    re.findall(r'\{(\w+)\}', base[key])
                ):
                    raise ValueError('invalid translation: ' + key)
    return count


if __name__ == '__main__':
    print(f'validated {check()} localization keys')
