ALTER TABLE reports DROP CONSTRAINT reports_target_type_check;
ALTER TABLE reports ADD CONSTRAINT reports_target_type_check
    CHECK (target_type IN ('thread', 'post', 'banner'));
ALTER TABLE reports ALTER COLUMN thread_id DROP NOT NULL;
ALTER TABLE reports ADD COLUMN banner_version uuid;
ALTER TABLE reports ADD CONSTRAINT reports_banner_target_check CHECK (
    (target_type = 'banner' AND banner_version IS NOT NULL AND thread_id IS NULL)
    OR (target_type <> 'banner' AND banner_version IS NULL AND thread_id IS NOT NULL)
);
DROP INDEX reports_user_target_idx;
DROP INDEX reports_guest_target_idx;
CREATE UNIQUE INDEX reports_user_target_idx ON reports (reporter_user_id, target_type, target_id)
    WHERE reporter_user_id IS NOT NULL AND target_type <> 'banner';
CREATE UNIQUE INDEX reports_guest_target_idx ON reports (guest_token_hash, target_type, target_id)
    WHERE guest_token_hash IS NOT NULL AND target_type <> 'banner';
CREATE UNIQUE INDEX reports_user_banner_idx ON reports (reporter_user_id, target_id, banner_version)
    WHERE reporter_user_id IS NOT NULL AND target_type = 'banner';
CREATE UNIQUE INDEX reports_guest_banner_idx ON reports (guest_token_hash, target_id, banner_version)
    WHERE guest_token_hash IS NOT NULL AND target_type = 'banner';
