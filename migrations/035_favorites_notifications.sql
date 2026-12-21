-- связи аккаунтов удаляются вместе с ресурсами и переживают обратимое скрытие
CREATE TABLE favorite_boards (
    user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    board_id bigint NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (user_id, board_id)
);
CREATE INDEX favorite_boards_page_idx ON favorite_boards (user_id, created_at DESC, board_id DESC);

CREATE TABLE favorite_threads (
    user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    thread_id bigint NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (user_id, thread_id)
);
CREATE INDEX favorite_threads_page_idx ON favorite_threads (user_id, created_at DESC, thread_id DESC);

CREATE TABLE thread_subscriptions (
    user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    thread_id bigint NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (user_id, thread_id)
);
CREATE INDEX thread_subscriptions_thread_idx ON thread_subscriptions (thread_id, user_id);
CREATE INDEX thread_subscriptions_page_idx
    ON thread_subscriptions (user_id, created_at DESC, thread_id DESC);

CREATE TABLE notifications (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    post_id bigint NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    read_at timestamptz,
    UNIQUE (user_id, post_id)
);
CREATE INDEX notifications_page_idx ON notifications (user_id, id DESC);
CREATE INDEX notifications_unread_idx ON notifications (user_id, id DESC) WHERE read_at IS NULL;
CREATE INDEX notifications_expiry_idx ON notifications (created_at, id);

-- причины проверяются повторно при чтении, а не сохраняют копию скрытого текста
CREATE TABLE notification_reasons (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    notification_id bigint NOT NULL REFERENCES notifications(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('op_reply', 'reference', 'subscription')),
    target_post_id bigint REFERENCES posts(id) ON DELETE CASCADE,
    CHECK ((kind = 'subscription') = (target_post_id IS NULL))
);
CREATE UNIQUE INDEX notification_reason_target_idx
    ON notification_reasons (notification_id, kind, target_post_id) WHERE target_post_id IS NOT NULL;
CREATE UNIQUE INDEX notification_reason_subscription_idx
    ON notification_reasons (notification_id, kind) WHERE target_post_id IS NULL;
