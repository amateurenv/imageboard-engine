-- быстрый проход ленты по дате создания и обратных ссылок по номеру поста
CREATE INDEX threads_public_created_idx
    ON threads (board_id, is_sticky DESC, created_at DESC, id DESC)
    WHERE NOT is_archived AND NOT is_hidden;

CREATE INDEX post_references_target_source_idx
    ON post_references (target_post_id, source_post_id);

DROP INDEX post_references_target_idx;
