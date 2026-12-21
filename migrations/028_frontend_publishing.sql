-- именное авторство задаётся только явно и хранится отдельно от права удаления
ALTER TABLE posts ADD COLUMN public_author_handle text;

-- после удаления поста тот же запрос не должен восстановить публикацию
CREATE TABLE publication_keys (
    key_hash text PRIMARY KEY,
    post_id bigint REFERENCES posts (id) ON DELETE SET NULL
);
CREATE INDEX publication_keys_post_idx ON publication_keys (post_id) WHERE post_id IS NOT NULL;

-- фиксируем версию принятого уведомления без сохранения его текста
ALTER TABLE users ADD COLUMN privacy_notice_version text;
ALTER TABLE users ADD COLUMN privacy_accepted_at timestamptz;
