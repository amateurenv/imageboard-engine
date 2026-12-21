"""сверить файлы сервера в обоих архивах после сборки"""

import json
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def server_files() -> set[str]:
    """панель получает только свои ресурсы и общие переводы"""

    paths = {path.relative_to(ROOT).as_posix() for path in (ROOT / "app").rglob("*.py")}
    paths.update({
        "app/api/admin.html", "app/api/theme.css", "app/api/theme.js",
        "app/api/ui/admin.svg", "app/api/ui/banner-editor.css",
        "app/api/ui/banner-editor.js", "app/api/ui/locale.js",
    })
    registry = "app/api/ui/locales/registry.json"
    paths.add(registry)
    for language in json.loads((ROOT / registry).read_text(encoding="utf-8")):
        for section in ("admin", "common", "errors"):
            paths.add(f"app/api/ui/locales/{language}/{section}.json")
    return paths


def compare(name: str, actual: list[str], expected: set[str]) -> None:
    """лишние файлы так же важны, как пропущенные"""

    if sorted(actual) != sorted(expected):
        extra = sorted(set(actual) - expected)
        missing = sorted(expected - set(actual))
        raise ValueError(f"{name}: лишние {extra}, пропущены {missing}, проверь повторы")
    print(f"{name}: проверено файлов {len(actual)}")


def check(directory: Path) -> None:
    # в пустой каталог сборка кладёт по одному архиву каждого вида
    wheel, = directory.glob("*.whl")
    source, = directory.glob("*.tar.gz")
    files = server_files()
    prefix = source.name.removesuffix(".tar.gz")
    metadata = {f"{prefix}.dist-info/{part}" for part in ("METADATA", "WHEEL", "RECORD")}
    with zipfile.ZipFile(wheel) as package:
        compare(wheel.name, package.namelist(), files | metadata)

    # сверяем имена прямо в архиве, ничего не распаковываем
    source_files = files | {"pyproject.toml", "BACKEND.md", "PKG-INFO", ".gitignore"}
    with tarfile.open(source) as archive:
        compare(source.name, archive.getnames(), {f"{prefix}/{name}" for name in source_files})


if __name__ == "__main__":
    check(Path(sys.argv[1]))
