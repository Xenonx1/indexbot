"""PostgreSQL (Neon) storage. Tables are prefixed with tvs_ so they never clash with other bots."""
import asyncio
import json
import logging
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import asyncpg

import config
from utils import make_fp, parse_query

log = logging.getLogger("db")
pool = None

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS tvs_chats (
    chat_id  BIGINT PRIMARY KEY,
    title    TEXT NOT NULL DEFAULT '',
    added_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE tvs_chats ADD COLUMN IF NOT EXISTS cp_video BIGINT NOT NULL DEFAULT 0;
ALTER TABLE tvs_chats ADD COLUMN IF NOT EXISTS cp_doc   BIGINT NOT NULL DEFAULT 0;
ALTER TABLE tvs_chats ADD COLUMN IF NOT EXISTS indexing BOOLEAN NOT NULL DEFAULT FALSE;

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
ALTER TABLE tvs_videos ADD COLUMN IF NOT EXISTS fp TEXT;
ALTER TABLE tvs_videos ADD COLUMN IF NOT EXISTS tsv tsvector
    GENERATED ALWAYS AS (to_tsvector('simple', search_text)) STORED;
CREATE INDEX IF NOT EXISTS tvs_videos_posted_idx ON tvs_videos (posted_at DESC);
CREATE INDEX IF NOT EXISTS tvs_videos_tsv_idx    ON tvs_videos USING GIN (tsv);
CREATE INDEX IF NOT EXISTS tvs_videos_tags_idx   ON tvs_videos USING GIN (hashtags);
CREATE INDEX IF NOT EXISTS idx_tvs_videos_title_trgm ON tvs_videos USING GIN (title gin_trgm_ops);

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
                command_timeout=300,
            )
            async with pool.acquire() as con:
                await con.execute(SCHEMA)
            break
        except Exception as exc:  # noqa: BLE001
            last = exc
            pool = None
            log.warning("Database connect attempt %s failed: %s", attempt, exc)
            await asyncio.sleep(min(2 * attempt, 10))
    else:
        raise RuntimeError(f"Could not connect to the database: {last}")

    # One-time upgrade of older data: fingerprint every video, remove duplicates, then enforce uniqueness.
    filled = await _fill_fingerprints()
    removed = await dedupe()
    await _run("execute", "CREATE UNIQUE INDEX IF NOT EXISTS tvs_videos_fp_uq ON tvs_videos (fp)")
    if filled or removed:
        log.info("Upgrade: fingerprinted %s videos, removed %s duplicates", filled, removed)
    log.info("Database ready")


async def _run(method, query, *args):
    for attempt in (1, 2):  # retry once if Neon closed an idle connection
        try:
            return await getattr(pool, method)(query, *args)
        except (asyncpg.exceptions.ConnectionDoesNotExistError,
                asyncpg.exceptions.InterfaceError, ConnectionResetError):
            if attempt == 2:
                raise
            await asyncio.sleep(0.5)


async def _fill_fingerprints():
    total = 0
    while True:
        rows = await _run("fetch", "SELECT id, title, size FROM tvs_videos WHERE fp IS NULL ORDER BY id LIMIT 5000")
        if not rows:
            return total
        await _run(
            "execute",
            "UPDATE tvs_videos t SET fp = d.fp FROM "
            "(SELECT unnest($1::bigint[]) AS id, unnest($2::text[]) AS fp) d WHERE t.id = d.id",
            [r["id"] for r in rows], [make_fp(r["title"], r["size"]) for r in rows])
        total += len(rows)


async def dedupe():
    """Delete duplicate videos (same title + same size), also across different chats.
    The oldest post is kept. Returns how many were removed."""
    n = await _run(
        "fetchval",
        "WITH d AS (DELETE FROM tvs_videos WHERE id IN ("
        "  SELECT id FROM (SELECT id, row_number() OVER (PARTITION BY fp ORDER BY posted_at, id) AS rn "
        "                  FROM tvs_videos WHERE fp IS NOT NULL) t WHERE rn > 1) RETURNING 1) "
        "SELECT count(*) FROM d")
    return n or 0


# ---------------- chats ----------------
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
        "SELECT c.chat_id, c.title, c.indexing, (SELECT count(*) FROM tvs_videos v WHERE v.chat_id=c.chat_id) AS videos "
        "FROM tvs_chats c ORDER BY c.added_at")


async def sample_msg_ids(chat_id, n=5):
    rows = await _run("fetch", "SELECT msg_id FROM tvs_videos WHERE chat_id=$1 ORDER BY id DESC LIMIT $2", chat_id, n)
    return [r["msg_id"] for r in rows]


async def chat_ids():
    return {r["chat_id"] for r in await _run("fetch", "SELECT chat_id FROM tvs_chats")}


# ---------------- indexing progress ----------------
async def get_checkpoints(chat_id):
    row = await _run("fetchrow", "SELECT cp_video, cp_doc FROM tvs_chats WHERE chat_id=$1", chat_id)
    return {"cp_video": row["cp_video"] if row else 0, "cp_doc": row["cp_doc"] if row else 0}


async def set_checkpoint(chat_id, column, value):
    if column not in ("cp_video", "cp_doc"):
        raise ValueError(column)
    await _run("execute", f"UPDATE tvs_chats SET {column}=$2 WHERE chat_id=$1", chat_id, value)


async def reset_checkpoints(chat_id):
    await _run("execute", "UPDATE tvs_chats SET cp_video=0, cp_doc=0 WHERE chat_id=$1", chat_id)


async def set_indexing(chat_id, flag):
    await _run("execute", "UPDATE tvs_chats SET indexing=$2 WHERE chat_id=$1", chat_id, flag)


async def indexing_chats():
    return [r["chat_id"] for r in await _run("fetch", "SELECT chat_id FROM tvs_chats WHERE indexing ORDER BY added_at")]


# ---------------- videos ----------------
_INSERT_MANY = """
INSERT INTO tvs_videos (chat_id, msg_id, title, hashtags, search_text, mime, size, duration, posted_at, fp)
SELECT x.chat_id, x.msg_id, x.title, COALESCE(string_to_array(NULLIF(x.tags, ''), ' '), '{}'::text[]),
       x.search_text, x.mime, x.size, x.duration, x.posted_at, x.fp
FROM jsonb_to_recordset($1::jsonb) AS x(chat_id bigint, msg_id bigint, title text, tags text, search_text text,
                                        mime text, size bigint, duration int, posted_at timestamptz, fp text)
ON CONFLICT DO NOTHING
RETURNING id
"""

_UPSERT_ONE = """
INSERT INTO tvs_videos (chat_id, msg_id, title, hashtags, search_text, mime, size, duration, posted_at, fp)
VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
ON CONFLICT (chat_id, msg_id) DO UPDATE SET title=EXCLUDED.title, hashtags=EXCLUDED.hashtags,
    search_text=EXCLUDED.search_text, mime=EXCLUDED.mime, size=EXCLUDED.size,
    duration=EXCLUDED.duration, fp=EXCLUDED.fp
RETURNING (xmax = 0) AS inserted
"""


async def add_videos(rows, update=False):
    """Save many videos at once. A video whose chat/message or title+size already exists is skipped
    (nothing is overwritten, no duplicates). With update=True existing rows get refreshed instead.
    Returns the number of NEW videos."""
    if not rows:
        return 0
    if not update:
        payload = json.dumps([{
            "chat_id": v["chat_id"], "msg_id": v["msg_id"], "title": v["title"],
            "tags": " ".join(v["hashtags"]), "search_text": v["search_text"], "mime": v["mime"],
            "size": v["size"], "duration": v["duration"], "posted_at": v["posted_at"].isoformat(),
            "fp": v["fp"],
        } for v in rows])
        return len(await _run("fetch", _INSERT_MANY, payload))
    new = 0
    for v in rows:
        try:
            r = await _run("fetchrow", _UPSERT_ONE, v["chat_id"], v["msg_id"], v["title"], v["hashtags"],
                           v["search_text"], v["mime"], v["size"], v["duration"], v["posted_at"], v["fp"])
        except asyncpg.exceptions.UniqueViolationError:
            # the refreshed title+size now equals another video: this one is the duplicate
            await _run("execute", "DELETE FROM tvs_videos WHERE chat_id=$1 AND msg_id=$2", v["chat_id"], v["msg_id"])
            continue
        if r and r["inserted"]:
            new += 1
    return new


async def delete_by_ids(video_ids):
    if video_ids:
        await _run("execute", "DELETE FROM tvs_videos WHERE id = ANY($1::bigint[])", list(video_ids))


async def delete_messages(chat_id, msg_ids):
    if msg_ids:
        await _run("execute", "DELETE FROM tvs_videos WHERE chat_id=$1 AND msg_id = ANY($2::bigint[])",
                   chat_id, list(msg_ids))


_COLUMNS = ("SELECT v.id, v.chat_id, v.msg_id, v.title, v.hashtags, v.size, v.duration, v.posted_at, "
            "c.title AS chat_title FROM tvs_videos v LEFT JOIN tvs_chats c ON c.chat_id = v.chat_id")


async def search(q, limit, offset):
    """
    Search using Neon pg_trgm for ultra-fast fuzzy matching.
    '#tag' filters by array, text sorts by closest trigram match.
    """
    tags, terms = parse_query(q)
    
    args = []
    where = []
    order = "v.posted_at DESC, v.id DESC"
    
    # Rebuild the user's text query (excluding the #hashtags)
    search_str = " ".join([t[0] for t in terms]) if terms else ""
    
    if search_str:
        args.append(search_str)
        # Search BOTH the raw title and the hidden normalized search text to improve forgiveness
        where.append(f"(v.title ILIKE '%' || ${len(args)} || '%' OR v.search_text ILIKE '%' || ${len(args)} || '%')")
        # Use trigram distance operator <-> to sort the most relevant fuzz matches to the top
        order = f"v.title <-> ${len(args)}, " + order
        
    if tags:
        args.append(tags)
        where.append(f"v.hashtags @> ${len(args)}::text[]")
        
    sql = _COLUMNS + (" WHERE " + " AND ".join(where) if where else "")
    args += [limit + 1, offset]
    sql += f" ORDER BY {order} LIMIT ${len(args) - 1} OFFSET ${len(args)}"
    
    try:
        rows = await _run("fetch", sql, *args)
    except Exception as exc:
        log.warning("Search query failed: %s", exc)
        rows = []
        
    if not rows:
        rows = []
        
    return rows[:limit], len(rows) > limit


async def stats():
    return await _run(
        "fetchrow",
        "SELECT count(*) AS videos, COALESCE(sum(size),0) AS bytes, (SELECT count(*) FROM tvs_chats) AS chats "
        "FROM tvs_videos")


# ---------------- per-user view mode ----------------
async def get_grid(user_id):
    return bool(await _run("fetchval", "SELECT grid FROM tvs_users WHERE user_id=$1", user_id))


async def set_grid(user_id, grid):
    await _run("execute",
               "INSERT INTO tvs_users (user_id, grid) VALUES ($1,$2) "
               "ON CONFLICT (user_id) DO UPDATE SET grid = EXCLUDED.grid", user_id, grid)


# ---------------- AI Hashtag Generation ----------------
import google.generativeai as genai

async def ai_generate_hashtags(filename):
    """Uses Google Gemini API to retroactively generate tags for a file without crashing Render."""
    try:
        # Define API key here, or fetch from config.py if you set it there:
        api_key = getattr(config, 'GEMINI_API_KEY', "YOUR_GEMINI_API_KEY") 
        if api_key == "YOUR_GEMINI_API_KEY":
            log.error("Please add a real Gemini API Key to use the AI tagging feature.")
            return []
            
        genai.configure(api_key=api_key)
        model = genai.GenerativeModel('gemini-1.5-flash')
        
        prompt = f"Analyze this media filename: '{filename}'. Generate 3 to 5 highly relevant categorizing hashtags (e.g. genre, resolution, franchise). Return ONLY the hashtags separated by spaces, nothing else."
        
        # to_thread prevents the bot from freezing while waiting for Google's servers
        response = await asyncio.to_thread(model.generate_content, prompt)
        tags = response.text.strip().split()
        
        # Clean up output
        return [tag.lower() for tag in tags if tag.startswith("#")]
        
    except Exception as e:
        log.warning("AI Tagging Error: %s", e)
        return []

async def retag_database():
    """
    Finds all videos in the database that have no tags, and asks Gemini to tag them.
    You can trigger this function via a special bot command (e.g., /retag).
    """
    log.info("Starting AI Retagging task...")
    
    # Fetch videos that have an empty hashtag array
    videos = await _run("fetch", "SELECT id, title FROM tvs_videos WHERE hashtags = '{}' ORDER BY id")
    
    if not videos:
        log.info("No untagged videos found. Database is fully tagged!")
        return
        
    for video in videos:
        log.info("Generating tags for: %s", video['title'])
        new_tags = await ai_generate_hashtags(video['title'])
        
        if new_tags:
            # Save the new AI tags back to the database
            await _run("execute", "UPDATE tvs_videos SET hashtags = $1 WHERE id = $2", new_tags, video['id'])
            
        # VERY IMPORTANT: Wait 4 seconds between requests to avoid hitting the free Gemini API limits
        await asyncio.sleep(4)
        
    log.info("AI Retagging complete!")
