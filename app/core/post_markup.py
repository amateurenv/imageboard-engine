"""текстовая разметка, ссылки и автоматический заголовок"""

import re

from app.core.pagination import MAX_PUBLIC_ID

MARKUP = re.compile(r"\[(b|i|s|spoiler|code)\]([\s\S]*?)\[/\1\]|^>(?!>) ?([^\n]*)", re.M)
QUOTE_BLOCK = re.compile(r"(^>(?!>) ?[^\n]*(?:\n>(?!>) ?[^\n]*)*)", re.M)
QUOTE_PREFIX = re.compile(r"^>(?!>) ?", re.M)
REFERENCE = re.compile(r">>([0-9]+)")
EXCERPT_MARKUP = re.compile(
    r"\[(b|i|s|spoiler|code)\]([\s\S]*?)\[/\1\]|" + QUOTE_BLOCK.pattern, re.M,
)
EXCERPT_QUOTED_TAGS = re.compile(
    r"\[(code)\]([\s\S]*?)\[/\1\]|\[(b|i|s|spoiler)\]([^\n]*?)\[/\3\]",
)


def automatic_subject(body: str, limit: int) -> str:
    """извлечь короткий заголовок из видимого текста"""

    body = QUOTE_BLOCK.sub(lambda match: QUOTE_PREFIX.sub("", match[0]), body)
    visible = MARKUP.sub(
        lambda match: " " if match[1] == "spoiler" else match[2] or match[3] or "", body,
    )
    text = " ".join(visible.split())
    limit = min(80, limit)
    if len(text) <= limit or limit == 0:
        return text[:limit]
    head = text[:limit - 1]
    if not text[limit - 1].isspace() and not head.endswith(" "):
        head = head.rsplit(" ", 1)[0] if " " in head else head
    return head.rstrip() + "…"


def reference_ids(body: str) -> list[int]:
    """извлечь уникальные номера за пределами фрагментов кода"""

    body = QUOTE_BLOCK.sub(lambda match: QUOTE_PREFIX.sub("", match[0]), body)
    text = MARKUP.sub(
        lambda match: " " if match[1] == "code" else f" {match[2] or match[3] or ''} ", body,
    )
    ids = (int(raw) for raw in REFERENCE.findall(text) if len(raw) <= 19)
    return list(dict.fromkeys(post_id for post_id in ids if 0 < post_id <= MAX_PUBLIC_ID))


def visible_excerpt(body: str, limit: int = 320) -> str:
    """извлечь видимый фрагмент для карточки популярного треда"""

    def remove_quoted_tag(match: re.Match[str]) -> str:
        return " " if match[3] == "spoiler" else match[2] or match[4] or ""

    def remove_markup(match: re.Match[str]) -> str:
        if match[3] is not None:
            return EXCERPT_QUOTED_TAGS.sub(remove_quoted_tag, QUOTE_PREFIX.sub("", match[3]))
        return " " if match[1] == "spoiler" else match[2]

    text = " ".join(EXCERPT_MARKUP.sub(remove_markup, body).split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"
