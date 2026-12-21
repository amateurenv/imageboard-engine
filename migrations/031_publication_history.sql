-- writers должны быть остановлены и завершены до захвата блокировок родителей и детей
LOCK TABLE boards, threads, posts IN SHARE ROW EXCLUSIVE MODE;

CREATE TABLE publication_history_state (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    tracking_started_at timestamptz NOT NULL,
    prehistory_complete boolean NOT NULL,
    initial_posts bigint NOT NULL,
    initial_threads bigint NOT NULL,
    journal_retained_from timestamptz NOT NULL
);

INSERT INTO publication_history_state
SELECT true, boundary, COALESCE(current_setting('imageboard.fresh_install', true), '') = 'true'
       AND NOT EXISTS (SELECT 1 FROM threads) AND NOT EXISTS (SELECT 1 FROM posts),
       (SELECT count(*) FROM posts), (SELECT count(*) FROM threads),
       boundary - interval '168 hours'
FROM (SELECT clock_timestamp() AS boundary) AS stamp;

-- отсутствие FK сохраняет историю после удаления доски и не блокирует её строку
CREATE TABLE board_publication_history (
    board_id bigint PRIMARY KEY,
    published_posts bigint NOT NULL DEFAULT 0 CHECK (published_posts >= 0),
    created_threads bigint NOT NULL DEFAULT 0 CHECK (created_threads >= 0)
);

INSERT INTO board_publication_history
SELECT b.id, COALESCE(p.total, 0), COALESCE(t.total, 0)
FROM boards b
LEFT JOIN (SELECT board_id, count(*) AS total FROM threads GROUP BY board_id) t ON t.board_id=b.id
LEFT JOIN (SELECT t.board_id, count(*) AS total FROM posts p JOIN threads t ON t.id=p.thread_id
           GROUP BY t.board_id) p ON p.board_id=b.id;

CREATE TABLE publication_history_facts (
    post_id bigint PRIMARY KEY,
    board_id bigint NOT NULL,
    created_at timestamptz NOT NULL
);
CREATE INDEX publication_history_board_time_idx
    ON publication_history_facts (board_id, created_at, post_id);
CREATE INDEX publication_history_time_idx ON publication_history_facts (created_at, post_id);

INSERT INTO publication_history_facts
SELECT p.id, t.board_id, p.created_at FROM posts p JOIN threads t ON t.id=p.thread_id
WHERE p.created_at >= (SELECT journal_retained_from FROM publication_history_state);

CREATE FUNCTION record_created_thread_history() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO board_publication_history (board_id, created_threads) VALUES (NEW.board_id, 1)
    ON CONFLICT (board_id) DO UPDATE
        SET created_threads=board_publication_history.created_threads+1;
    RETURN NEW;
END;
$$;
CREATE TRIGGER publication_history_thread_insert AFTER INSERT ON threads
FOR EACH ROW EXECUTE FUNCTION record_created_thread_history();

CREATE FUNCTION record_published_post_history() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE origin_board bigint;
BEGIN
    SELECT board_id INTO STRICT origin_board FROM threads WHERE id=NEW.thread_id;
    INSERT INTO board_publication_history (board_id, published_posts) VALUES (origin_board, 1)
    ON CONFLICT (board_id) DO UPDATE
        SET published_posts=board_publication_history.published_posts+1;
    INSERT INTO publication_history_facts VALUES (NEW.id, origin_board, NEW.created_at);
    RETURN NEW;
END;
$$;
CREATE TRIGGER publication_history_post_insert AFTER INSERT ON posts
FOR EACH ROW EXECUTE FUNCTION record_published_post_history();
