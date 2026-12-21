CREATE TABLE board_categories (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 1000),
    position integer NOT NULL DEFAULT 0
);

CREATE INDEX board_categories_order_idx ON board_categories (position, id);
ALTER TABLE boards ADD COLUMN category_id bigint REFERENCES board_categories (id) ON DELETE SET NULL;
ALTER TABLE boards ADD CONSTRAINT boards_public_category_check
    CHECK (category_id IS NULL OR board_type = 'public');
CREATE INDEX boards_category_order_idx ON boards (category_id, position, id)
    WHERE board_type = 'public';
