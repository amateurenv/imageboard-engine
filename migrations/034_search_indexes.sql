-- поисковая нормализация не меняет исходный текст или публичные адреса
CREATE FUNCTION search_normalize(value text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
RETURN translate(lower(normalize(value, NFC) COLLATE "und-x-icu"), 'ё', 'е');

-- сохранённый вектор не требует повторно разбирать каждый пост при ранжировании
ALTER TABLE posts ADD COLUMN search_vector tsvector GENERATED ALWAYS AS
    (to_tsvector('pg_catalog.russian'::regconfig, search_normalize(body))) STORED;
CREATE INDEX posts_search_ru_gin ON posts USING gin (search_vector) WHERE NOT is_hidden;
CREATE INDEX threads_search_ru_gin ON threads USING gin
    (to_tsvector('pg_catalog.russian'::regconfig, search_normalize(subject)))
    WHERE NOT is_hidden;
CREATE INDEX boards_search_ru_gin ON boards USING gin
    (to_tsvector('pg_catalog.russian'::regconfig, search_normalize(title)))
    WHERE is_active;
CREATE INDEX boards_search_title_prefix_idx ON boards
    (search_normalize(title) text_pattern_ops) WHERE is_active;
CREATE INDEX boards_search_slug_prefix_idx ON boards
    (search_normalize(slug) text_pattern_ops) WHERE is_active;
CREATE INDEX threads_search_board_idx ON threads (board_id, id) WHERE NOT is_hidden;
