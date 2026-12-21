"""снимок читается одним sql, кеш защищён от изменения доступа"""

import json
from datetime import timedelta

from asyncpg import Connection, Pool

from app.core.site_settings import StatisticsSettings

STATISTICS_ACCESS_LOCK = 639661

AGGREGATE_SQL = """
WITH instant AS (SELECT statement_timestamp() AS as_of),
eligible AS (
    SELECT id FROM boards WHERE is_active AND board_type IN ('public','profile')
    AND ($1::bigint IS NULL OR id=$1)
),
state AS (SELECT * FROM publication_history_state)
SELECT instant.as_of, state.tracking_started_at, state.prehistory_complete,
    state.journal_retained_from,
    (SELECT count(*) FROM eligible)::bigint AS board_count,
    (SELECT COALESCE(sum(h.published_posts),0)::bigint FROM board_publication_history h
     JOIN eligible b ON b.id=h.board_id) AS historical_posts,
    (SELECT count(*) FROM publication_history_facts f JOIN eligible b ON b.id=f.board_id
     WHERE f.created_at >= instant.as_of - $2::interval AND f.created_at < instant.as_of)
     AS activity_posts
FROM instant CROSS JOIN state
"""


async def global_statistics_settings(connection: Connection) -> StatisticsSettings:
    raw = await connection.fetchval("SELECT value FROM site_settings WHERE key='statistics'")
    return StatisticsSettings.model_validate_json(raw) if raw else StatisticsSettings()


class StatisticsRepository:
    def __init__(self, pool: Pool) -> None:
        self.pool = pool

    async def public_rates(self, connection: Connection, hours: int, show_speed: bool) -> dict:
        # общий кеш и один агрегат не создают отдельный запрос для каждой карточки
        scope = "public-board-rates"
        await connection.execute(
            "SELECT pg_advisory_xact_lock(639662, hashtext($1))", scope,
        )
        cached = await connection.fetchval(
            "SELECT payload FROM statistics_snapshots WHERE scope=$1 AND window_hours=$2 "
            "AND expires_at > clock_timestamp()", scope, hours,
        )
        if cached:
            return json.loads(cached)
        rows = await connection.fetch("""
            WITH instant AS (SELECT statement_timestamp() AS as_of), eligible AS (
                SELECT id,slug,
                    COALESCE((statistics_overrides->>'activity_window_hours')::int,$1) AS hours,
                    COALESCE((statistics_overrides->>'show_speed')::boolean,$2) AS show_speed
                FROM boards WHERE is_active AND board_type='public'
            )
            SELECT e.slug,e.hours,instant.as_of,
                CASE WHEN e.show_speed AND instant.as_of - make_interval(hours=>e.hours)
                    >= s.journal_retained_from
                    THEN count(f.post_id)::double precision / e.hours ELSE NULL END AS rate,
                instant.as_of - make_interval(hours=>e.hours) >= s.journal_retained_from
                    AND (s.prehistory_complete OR instant.as_of - make_interval(hours=>e.hours)
                    >= s.tracking_started_at) AS complete
            FROM eligible e CROSS JOIN instant CROSS JOIN publication_history_state s
            LEFT JOIN publication_history_facts f ON f.board_id=e.id
                AND f.created_at >= instant.as_of - make_interval(hours=>e.hours)
                AND f.created_at < instant.as_of
            GROUP BY e.id,e.slug,e.hours,e.show_speed,instant.as_of,
                s.journal_retained_from,s.prehistory_complete,s.tracking_started_at
            ORDER BY e.id
        """, hours, show_speed)
        generated = await connection.fetchval("SELECT clock_timestamp()")
        as_of = rows[0]["as_of"] if rows else generated
        if generated - as_of >= timedelta(seconds=60):
            raise TimeoutError("statistics calculation exceeded TTL")
        data = {
            "as_of": as_of.isoformat(), "generated_at": generated.isoformat(),
            "items": [{"slug": row["slug"], "posts_per_hour": row["rate"],
                       "window_hours": row["hours"], "activity_complete": row["complete"]}
                      for row in rows],
        }
        await connection.execute(
            "INSERT INTO statistics_snapshots VALUES ($1,$2,$3::jsonb,$4) "
            "ON CONFLICT(scope,window_hours) DO UPDATE "
            "SET payload=EXCLUDED.payload,expires_at=EXCLUDED.expires_at",
            scope, hours, json.dumps(data), as_of + timedelta(seconds=60),
        )
        return data

    async def lock_board(self, connection: Connection, slug: str, kind: str):
        return await connection.fetchrow(
            "SELECT id,owner_user_id,statistics_overrides FROM boards "
            "WHERE slug=$1 AND board_type=$2 AND ($2='public' OR is_active) FOR UPDATE", slug, kind,
        )

    async def shared_access(self, connection: Connection) -> None:
        await connection.execute("SELECT pg_advisory_xact_lock_shared($1)", STATISTICS_ACCESS_LOCK)

    async def resolve(self, connection: Connection, slug: str, kind: str):
        return await connection.fetchrow(
            "SELECT id,owner_user_id,statistics_overrides FROM boards "
            "WHERE slug=$1 AND board_type=$2 AND is_active", slug, kind,
        )

    async def snapshot(self, connection: Connection, identity: int | None, hours: int) -> dict:
        scope = "site" if identity is None else f"board:{identity}"
        await connection.execute(
            "SELECT pg_advisory_xact_lock(639662, hashtext($1))", f"statistics:{scope}:{hours}",
        )
        cached = await connection.fetchval(
            "SELECT payload FROM statistics_snapshots WHERE scope=$1 AND window_hours=$2 "
            "AND expires_at > clock_timestamp()", scope, hours,
        )
        if cached:
            return json.loads(cached)
        row = await connection.fetchrow(AGGREGATE_SQL, identity, timedelta(hours=hours))
        if row is None:
            raise RuntimeError("publication history is not initialized")
        generated = await connection.fetchval("SELECT clock_timestamp()")
        if generated - row["as_of"] >= timedelta(seconds=60):
            raise TimeoutError("statistics calculation exceeded TTL")
        start = row["as_of"] - timedelta(hours=hours)
        retained = start >= row["journal_retained_from"]
        complete = retained and (row["prehistory_complete"] or start >= row["tracking_started_at"])
        activity = row["activity_posts"] if retained else None
        data = {
            "historical_posts": row["historical_posts"], "activity_posts": activity,
            "posts_per_hour": activity / hours if activity is not None else None,
            "window_hours": hours, "tracking_started_at": row["tracking_started_at"].isoformat(),
            "history_complete": row["prehistory_complete"], "activity_complete": complete,
            "as_of": row["as_of"].isoformat(), "generated_at": generated.isoformat(),
            "board_count": row["board_count"],
        }
        await connection.execute(
            "INSERT INTO statistics_snapshots VALUES ($1,$2,$3::jsonb,$4) "
            "ON CONFLICT(scope,window_hours) DO UPDATE "
            "SET payload=EXCLUDED.payload,expires_at=EXCLUDED.expires_at",
            scope, hours, json.dumps(data), row["as_of"] + timedelta(seconds=60),
        )
        return data

    async def save_overrides(self, connection: Connection, identity: int, values: dict) -> None:
        await connection.execute(
            "UPDATE boards SET statistics_overrides=statistics_overrides || $2::jsonb WHERE id=$1",
            identity, json.dumps(values),
        )
