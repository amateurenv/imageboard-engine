"""параметризованные запросы публичного поиска"""

from asyncpg import Connection, Record

QUERY = """
WITH lex AS (
 SELECT plainto_tsquery('pg_catalog.russian', search_normalize($1)) AS exact,
        tsvector_to_array(to_tsvector('pg_catalog.russian', search_normalize($1))) AS words
), q AS (
 SELECT exact, CASE WHEN cardinality(words) > 0 THEN
   to_tsquery('pg_catalog.simple', (SELECT string_agg(quote_literal(w) || ':*', ' & ')
                                   FROM unnest(words) AS w))
 ELSE NULL END AS prefix FROM lex
)
"""

BOARDS_SQL = QUERY + """
, matches AS (
 SELECT b.id, b.slug, b.title, b.is_nsfw, b.board_type,
   CASE WHEN search_normalize(b.slug)=search_normalize($1)
              OR search_normalize(b.title)=search_normalize($1) THEN 3
        WHEN starts_with(search_normalize(b.slug),search_normalize($1))
              OR starts_with(search_normalize(b.title),search_normalize($1)) THEN 2
        ELSE 1 END AS tier,
   CASE WHEN to_tsvector('pg_catalog.russian',search_normalize(b.title)) @@ q.prefix
        THEN floor(ts_rank_cd(to_tsvector('pg_catalog.russian',search_normalize(b.title)),
                              q.prefix)*1000000)::bigint ELSE 0 END AS rank
 FROM boards b CROSS JOIN q
 WHERE b.is_active AND b.board_type=$2 AND (
   starts_with(search_normalize(b.slug),search_normalize($1)) OR
   starts_with(search_normalize(b.title),search_normalize($1)) OR
   to_tsvector('pg_catalog.russian',search_normalize(b.title)) @@ q.prefix)
)
SELECT * FROM matches WHERE ($3::bigint IS NULL OR (tier,rank,id)<($3,$4,$5))
ORDER BY tier DESC,rank DESC,id DESC LIMIT $6
"""

COMMENTS_SQL = QUERY + """
, visible_threads AS MATERIALIZED (
 SELECT t.id, t.thread_number, t.is_archived, t.board_id,
        (SELECT min(op.id) FROM posts op WHERE op.thread_id=t.id) AS op_id
 FROM threads t JOIN boards b ON b.id=t.board_id AND b.is_active
 WHERE NOT t.is_hidden AND ($2::bigint IS NULL OR b.id=$2)
), matches AS (
 SELECT p.id,
        CASE WHEN p.search_vector @@ q.exact THEN 2 ELSE 1 END AS tier,
        floor(ts_rank_cd(p.search_vector,q.prefix)*1000000)::bigint AS rank
 FROM posts p JOIN visible_threads t ON t.id=p.thread_id
 CROSS JOIN q
 WHERE NOT p.is_hidden AND p.search_vector @@ q.prefix
 AND p.id > t.op_id
), page AS MATERIALIZED (
 SELECT * FROM matches WHERE ($3::bigint IS NULL OR (tier,rank,id)<($3,$4,$5))
 ORDER BY tier DESC,rank DESC,id DESC LIMIT $6
)
SELECT page.id,b.slug,b.board_type,t.thread_number,t.is_archived,p.created_at,
       left(p.body,240) AS excerpt,page.tier,page.rank
FROM page JOIN posts p ON p.id=page.id JOIN threads t ON t.id=p.thread_id
JOIN boards b ON b.id=t.board_id
ORDER BY page.tier DESC,page.rank DESC,page.id DESC
"""

THREADS_SQL = QUERY + """
, candidates AS (
 SELECT t.id FROM threads t CROSS JOIN q WHERE NOT t.is_hidden
   AND to_tsvector('pg_catalog.russian',search_normalize(t.subject)) @@ q.prefix
 UNION
 SELECT p.thread_id FROM posts p CROSS JOIN q WHERE NOT p.is_hidden
   AND p.search_vector @@ q.prefix
   AND p.id=(SELECT min(op.id) FROM posts op WHERE op.thread_id=p.thread_id)
), matches AS (
 SELECT t.id,b.slug,b.board_type,t.thread_number,t.subject,t.is_archived,t.created_at,
   left(op.body,240) AS excerpt,
   CASE WHEN op.search_vector @@ q.exact OR
                  to_tsvector('pg_catalog.russian',search_normalize(t.subject)) @@ q.exact
        THEN 2 ELSE 1 END AS tier,
   floor(greatest(ts_rank_cd(op.search_vector,q.prefix),
     ts_rank_cd(to_tsvector('pg_catalog.russian',search_normalize(t.subject)),q.prefix))
     *1000000)::bigint AS rank
 FROM candidates c JOIN threads t ON t.id=c.id AND NOT t.is_hidden
 JOIN boards b ON b.id=t.board_id AND b.is_active
 JOIN LATERAL (SELECT p.* FROM posts p WHERE p.thread_id=t.id ORDER BY p.id LIMIT 1) op
   ON NOT op.is_hidden CROSS JOIN q
 WHERE ($2::bigint IS NULL OR b.id=$2)
)
SELECT * FROM matches WHERE ($3::bigint IS NULL OR (tier,rank,id)<($3,$4,$5))
ORDER BY tier DESC,rank DESC,id DESC LIMIT $6
"""


class SearchRepository:
    def __init__(self, connection: Connection) -> None:
        self.connection = connection

    async def normalize(self, query: str) -> tuple[str, int]:
        row = await self.connection.fetchrow(
            "SELECT search_normalize($1) AS text, "
            "numnode(plainto_tsquery('pg_catalog.russian',search_normalize($1))) AS nodes", query
        )
        assert row is not None
        return str(row["text"]), int(row["nodes"])

    async def board_id(self, slug: str, kind: str) -> int | None:
        return await self.connection.fetchval(
            "SELECT id FROM boards WHERE is_active AND slug=$1 AND board_type=$2", slug, kind
        )

    async def page(
        self, query: str, category: str, board_id: int | None,
        tier: int | None, rank: int | None, item_id: int | None, limit: int,
    ) -> list[Record]:
        sql = BOARDS_SQL if category in {"boards", "users"} else (
            THREADS_SQL if category == "threads" else COMMENTS_SQL
        )
        scope: str | int | None = (
            ("public" if category == "boards" else "profile")
            if category in {"boards", "users"} else board_id
        )
        return await self.connection.fetch(sql, query, scope, tier, rank, item_id, limit)
