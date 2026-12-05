"""PostgreSQL (Neon) storage. Tables are prefixed with tvs_ so they never clash with other bots."""
import asyncio
import logging
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import asyncpg

import config
from utils import tokenize

log = logging.getLogger("db")
pool = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS tvs_chats (
    chat_id  BIGINT PRIMARY KEY,
    title    TEXT NOT NULL DEFAULT '',
    added_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS tvs_videos (
    id          BIGSERIAL PRIMARY KEY,
    chat_id     BIGINT NOT NULL,
    msg_id      BIGINT NOT NULL,
    title       TEXT NOT NULL,
    hashtags    TEXT[] NOT NULL DEFAULT '{}',
    search_text TEXT NOT NULL DEFAULT '',
    mime        TEXT NOT NULL DEFAULT 'video/mp4',
    size        BIGINT NOT NULL DEFAULT 0,
    duration    INT NOT NULL DEFAULT 0,
    posted_at   TIMESTAMPTZ NOT NULL,
    UNIQUE (chat_id, msg_id)
);
CREATE INDEX IF NOT EXISTS tvs_videos_posted_idx ON tvs_videos (posted_at DESC);
CREATE TABLE IF NOT EXISTS tvs_users (
    user_id BIGINT PRIMARY KEY,
    grid    BOOLEAN NOT NULL DEFAULT FALSE
);
"""


def clean_dsn(url):
    """asyncpg rejects a libpq option that Neon puts in its URLs."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "channel_binding"]
    if "neon.tech" in parts.netloc and not any(k == "sslmode" for k, _ in query):
        query.append(("sslmode", "require"))
    return urlunsplit(parts._replace(query=urlencode(query)))


async def init():
    global pool
    dsn = clean_dsn(config.DATABASE_URL)
    last = None
    for attempt in range(1, 7):  # Neon can need a few seconds to wake up
        try:
            pool = await asyncpg.create_pool(
                dsn, min_size=1, max_size=5,
                statement_cache_size=0,                 # needed for Neon's pooled connections
                max_inactive_connection_lifetime=60,    # drop idle links before Neon suspends
                command_timeout=60,
            )
            async with pool.acquire() as con:
                await con.execute(SCHEMA)
            log.info("Database ready")
            return
        except Exception as exc:  # noqa: BLE001
            last = exc
            log.warning("Database connect attempt %s failed: %s", attempt, exc)
            await asyncio.sleep(min(2 * attempt, 10))
    raise RuntimeError(f"Could not connect to the database: {last}")


async def _run(method, query, *args):
    for attempt in (1, 2):  # retry once if Neon closed an idle connection
        try:
            return await getattr(pool, method)(query, *args)
        except (asyncpg.exceptions.ConnectionDoesNotExistError,
                asyncpg.exceptions.InterfaceError, ConnectionResetError):
            if attempt == 2:
                raise
            await asyncio.sleep(0.5)


# ---- chats ----
async def add_chat(chat_id, title):
    await _run("execute",
               "INSERT INTO tvs_chats (chat_id, title) VALUES ($1,$2) "
               "ON CONFLICT (chat_id) DO UPDATE SET title = EXCLUDED.title", chat_id, title)


async def remove_chat(chat_id):
    deleted = await _run(
        "fetchval",
        "WITH d AS (DELETE FROM tvs_videos WHERE chat_id=$1 RETURNING 1) SELECT count(*) FROM d", chat_id)
    await _run("execute", "DELETE FROM tvs_chats WHERE chat_id=$1", chat_id)
    return deleted or 0


async def list_chats():
    return await _run(
        "fetch",
        "SELECT c.chat_id, c.title, (SELECT count(*) FROM tvs_videos v WHERE v.chat_id=c.chat_id) AS videos "
        "FROM tvs_chats c ORDER BY c.added_at")


async def chat_ids():
    return {r["chat_id"] for r in await _run("fetch", "SELECT chat_id FROM tvs_chats")}


# ---- videos ----
async def add_video(v):
    """Insert a video. Returns True if it was new."""
    row = await _run(
        "fetchval",
        "INSERT INTO tvs_videos (chat_id, msg_id, title, hashtags, search_text, mime, size, duration, posted_at) "
        "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT (chat_id, msg_id) DO NOTHING RETURNING id",
        v["chat_id"], v["msg_id"], v["title"], v["hashtags"], v["search_text"],
        v["mime"], v["size"], v["duration"], v["posted_at"])
    return row is not None


async def delete_by_ids(video_ids):
    if video_ids:
        await _run("execute", "DELETE FROM tvs_videos WHERE id = ANY($1::bigint[])", list(video_ids))


async def delete_messages(chat_id, msg_ids):
    if msg_ids:
        await _run("execute", "DELETE FROM tvs_videos WHERE chat_id=$1 AND msg_id = ANY($2::bigint[])",
                   chat_id, list(msg_ids))


async def search(q, limit, offset):
    """Whole-word search: every word typed must appear as a complete word in the
    title, file name or hashtags. Empty query returns the newest videos.
    Returns (rows, has_more)."""
    words = tokenize(q)[:8]
    args, where, order = [], [], "posted_at DESC, v.id DESC"
    for w in words:                      # words contain only letters/digits, safe for a regex
        args.append(r"\m" + w + r"\M")
        where.append(f"v.search_text ~ ${len(args)}")
    if len(words) > 1:                   # exact phrase first
        args.append(r"\m" + r"\s+".join(words) + r"\M")
        order = f"(v.search_text ~ ${len(args)}) DESC, " + order
    sql = ("SELECT v.id, v.chat_id, v.msg_id, v.title, v.size, v.duration, v.posted_at, c.title AS chat_title "
           "FROM tvs_videos v LEFT JOIN tvs_chats c ON c.chat_id = v.chat_id")
    if where:
        sql += " WHERE " + " AND ".join(where)
    args += [limit + 1, offset]
    sql += f" ORDER BY {order} LIMIT ${len(args) - 1} OFFSET ${len(args)}"
    rows = await _run("fetch", sql, *args)
    return rows[:limit], len(rows) > limit


async def stats():
    return await _run(
        "fetchrow",
        "SELECT count(*) AS videos, COALESCE(sum(size),0) AS bytes, (SELECT count(*) FROM tvs_chats) AS chats "
        "FROM tvs_videos")


# ---- per-user view mode ----
async def get_grid(user_id):
    return bool(await _run("fetchval", "SELECT grid FROM tvs_users WHERE user_id=$1", user_id))


async def set_grid(user_id, grid):
    await _run("execute",
               "INSERT INTO tvs_users (user_id, grid) VALUES ($1,$2) "
               "ON CONFLICT (user_id) DO UPDATE SET grid = EXCLUDED.grid", user_id, grid)
