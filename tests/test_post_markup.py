from app.core.post_markup import automatic_subject, reference_ids


def test_flat_markup_inside_quote() -> None:
    body = "> [code]>>10[/code] [spoiler]тайна[/spoiler] >>20\n[code]>>30[/code] >>40"

    assert automatic_subject(body, 200) == ">>10 >>20 >>30 >>40"
    assert reference_ids(body) == [20, 40]


def test_multiline_code_in_quote() -> None:
    body = "> [code]<img src=x>\n> >>10\n> [/code]\n> [b]видимый[/b] >>20\n>>30"

    assert automatic_subject(body, 200) == "<img src=x> >>10 видимый >>20 >>30"
    assert reference_ids(body) == [20, 30]
