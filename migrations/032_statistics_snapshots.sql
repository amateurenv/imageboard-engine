ALTER TABLE boards ADD COLUMN statistics_overrides jsonb NOT NULL DEFAULT '{}'::jsonb
    CHECK (jsonb_typeof(statistics_overrides) = 'object');

CREATE TABLE statistics_snapshots (
    scope text NOT NULL,
    window_hours integer NOT NULL CHECK (window_hours BETWEEN 1 AND 168),
    payload jsonb NOT NULL,
    expires_at timestamptz NOT NULL,
    PRIMARY KEY (scope, window_hours)
);

CREATE FUNCTION invalidate_statistics_snapshots() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- публикации не берут эту блокировку и не обновляют глобальную строку
    PERFORM pg_advisory_xact_lock(639661);
    DELETE FROM statistics_snapshots;
    RETURN NULL;
END;
$$;
CREATE TRIGGER statistics_board_insert_delete AFTER INSERT OR DELETE ON boards
FOR EACH STATEMENT EXECUTE FUNCTION invalidate_statistics_snapshots();
CREATE TRIGGER statistics_board_update AFTER UPDATE ON boards
FOR EACH ROW WHEN (OLD.is_active IS DISTINCT FROM NEW.is_active
                  OR OLD.board_type IS DISTINCT FROM NEW.board_type
                  OR OLD.statistics_overrides IS DISTINCT FROM NEW.statistics_overrides)
EXECUTE FUNCTION invalidate_statistics_snapshots();
CREATE TRIGGER statistics_settings_update AFTER UPDATE ON site_settings
FOR EACH ROW WHEN (NEW.key='statistics' AND OLD.value IS DISTINCT FROM NEW.value)
EXECUTE FUNCTION invalidate_statistics_snapshots();
CREATE TRIGGER statistics_settings_insert AFTER INSERT ON site_settings
FOR EACH ROW WHEN (NEW.key='statistics')
EXECUTE FUNCTION invalidate_statistics_snapshots();
CREATE TRIGGER statistics_settings_delete AFTER DELETE ON site_settings
FOR EACH ROW WHEN (OLD.key='statistics')
EXECUTE FUNCTION invalidate_statistics_snapshots();
