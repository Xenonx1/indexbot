"""Turns Telegram messages into database rows, and scans whole chats (resumable)."""
import asyncio
import logging

from telethon.errors import FloodWaitError
from telethon.tl.types import (
    DocumentAttributeAnimated,
    DocumentAttributeFilename,
    DocumentAttributeVideo,
    InputMessagesFilterDocument,
    InputMessagesFilterVideo,
)

import db
from utils import make_fp, make_meta, make_hashtags, make_search_text

log = logging.getLogger("indexer")

BATCH = 100          # videos saved to the database in one go
CHECKPOINT_EVERY = 300   # messages between progress saves


def video_info(msg, chat_id):
    """Dict describing the video in this message, or None if it has no video."""
    doc = getattr(msg, "document", None)
    if not doc or not getattr(doc, "size", 0):
        return None
    mime = (doc.mime_type or "").lower()
    file_name, duration, has_video_attr = None, 0, False
    for attr in doc.attributes:
        if isinstance(attr, DocumentAttributeAnimated):
            return None  # GIFs are not videos
        if isinstance(attr, DocumentAttributeFilename):
            file_name = attr.file_name
        if isinstance(attr, DocumentAttributeVideo):
            has_video_attr = True
            duration = int(attr.duration or 0)
    if not (mime.startswith("video/") or has_video_attr):
        return None
    if not mime.startswith("video/"):
        mime = "video/mp4"
    caption = msg.message or ""
    title, _ = make_meta(caption, file_name)
    tags = make_hashtags(caption, file_name, title)
    size = int(doc.size)
    return {
        "chat_id": chat_id,
        "msg_id": msg.id,
        "title": title,
        "hashtags": tags,
        "search_text": make_search_text(title, file_name, tags, caption),
        # Internal fields used by the rehashtag job; db.add_videos ignores these.
        "file_name": file_name or "",
        "caption": caption,
        "mime": mime,
        "size": size,
        "duration": duration,
        "posted_at": msg.date,
        "fp": make_fp(title, size),
    }


async def index_message(msg, chat_id):
    """Live indexing of one message. Returns True if a new video was saved."""
    info = video_info(msg, chat_id)
    return bool(info) and await db.add_videos([info]) == 1


async def _scan(user, chat_id, column, flt, start_id, update, on_flush):
    scanned = added = since = 0
    batch, last_id = [], start_id

    async def flush():
        nonlocal added, batch, since
        if batch:
            added += await db.add_videos(batch, update=update)
            batch = []
        since = 0
        await db.set_checkpoint(chat_id, column, last_id)   # progress is saved only after the data is
        await on_flush(scanned, added)

    # oldest to newest, starting right after the last saved position
    async for msg in user.iter_messages(chat_id, filter=flt, reverse=True, offset_id=start_id):
        scanned += 1
        since += 1
        last_id = msg.id
        info = video_info(msg, chat_id)
        if info:
            batch.append(info)
        if len(batch) >= BATCH or since >= CHECKPOINT_EVERY:
            await flush()
    await flush()
    return scanned, added


async def backfill(user, chat_id, progress=None, update=False):
    """Scan a chat's history with the user account.

    It remembers its position in the database, so after a restart or /stop it continues
    where it stopped, and running it again later only reads messages posted since.
    update=True (used by /reindex, after resetting the position) refreshes existing rows.
    Returns (messages_scanned, new_videos).
    """
    cps = await db.get_checkpoints(chat_id)
    total_scanned = total_added = 0
    for column, flt in (("cp_video", InputMessagesFilterVideo), ("cp_doc", InputMessagesFilterDocument)):
        base_s, base_a = total_scanned, total_added

        async def on_flush(scanned, added, base_s=base_s, base_a=base_a):
            if progress:
                await progress(base_s + scanned, base_a + added)

        s, a = await _scan(user, chat_id, column, flt, cps[column], update, on_flush)
        total_scanned += s
        total_added += a
    return total_scanned, total_added


async def rehashtag_existing(user, chat_id, progress=None):
    """Refresh hashtags and searchable metadata for videos already in the database.

    This does not rescan the complete chat history and does not change display titles
    or duplicate fingerprints. Deleted/unavailable Telegram messages are left intact.
    """
    from utils import make_hashtags, make_search_text

    peer = await user.get_input_entity(chat_id)
    after_id = 0
    scanned = updated = missing = skipped = 0

    while True:
        rows = await db.rehashtag_batch(chat_id, after_id=after_id, limit=BATCH)
        if not rows:
            break
        after_id = rows[-1]["id"]
        msg_ids = [row["msg_id"] for row in rows]
        while True:
            try:
                messages = await user.get_messages(peer, ids=msg_ids)
                break
            except FloodWaitError as exc:
                wait_seconds = int(exc.seconds) + 1
                log.warning("Telegram flood wait during rehashtag for chat %s: sleeping %s seconds",
                            chat_id, wait_seconds)
                await asyncio.sleep(wait_seconds)
        if not isinstance(messages, (list, tuple)):
            messages = [messages]
        by_id = {msg.id: msg for msg in messages if msg is not None}

        updates = []
        for row in rows:
            scanned += 1
            msg = by_id.get(row["msg_id"])
            if msg is None:
                missing += 1
                continue
            info = video_info(msg, chat_id)
            if not info:
                skipped += 1
                continue

            # Keep the existing title/fingerprint stable while refreshing every
            # caption line, filename token and derived hashtag.
            tags = make_hashtags(info["caption"], info["file_name"], info["title"])
            updates.append({
                "id": row["id"],
                "hashtags": tags,
                "search_text": make_search_text(
                    row["title"], info["file_name"], tags, info["caption"]),
            })

        updated += await db.update_rehashtags(updates)
        if progress:
            await progress(scanned, updated, missing, skipped)

    return {"scanned": scanned, "updated": updated, "missing": missing, "skipped": skipped}
