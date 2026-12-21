CREATE TABLE reports (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    target_type text NOT NULL CHECK (target_type IN ('thread', 'post')),
    target_id bigint NOT NULL,
    board_id bigint NOT NULL,
    thread_id bigint NOT NULL,
    reason text NOT NULL CHECK (reason IN ('spam', 'threats', 'personal_data', 'board_rules', 'other')),
    comment text CHECK (char_length(comment) <= 500),
    reporter_user_id bigint REFERENCES users(id) ON DELETE SET NULL,
    guest_token_hash text,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'dismissed', 'closed')),
    resolution text,
    created_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    CHECK ((status = 'open') = (resolved_at IS NULL))
);
CREATE UNIQUE INDEX reports_user_target_idx ON reports (reporter_user_id, target_type, target_id)
    WHERE reporter_user_id IS NOT NULL;
CREATE UNIQUE INDEX reports_guest_target_idx ON reports (guest_token_hash, target_type, target_id)
    WHERE guest_token_hash IS NOT NULL;
CREATE INDEX reports_queue_idx ON reports (status, created_at, id);
CREATE INDEX reports_resolved_idx ON reports (resolved_at, id) WHERE resolved_at IS NOT NULL;
