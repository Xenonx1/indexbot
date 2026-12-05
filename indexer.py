"""Turns Telegram messages into database rows."""
import logging

from telethon.tl.types import (
    DocumentAttributeAnimated,
    DocumentAttributeFilename,
    DocumentAttributeVideo,
    InputMessagesFilterDocument,
    InputMessagesFilterVideo,
)

import db
from utils import make_hashtags, make_search_text, make_title

log = logging.getLogger("indexer")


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
    title = make_title(caption, file_name)
    tags = make_hashtags(caption, title)
    return {
        "chat_id": chat_id,
        "msg_id": msg.id,
        "title": title,
        "hashtags": tags,
        "search_text": make_search_text(title, file_name, tags),
        "mime": mime,
        "size": int(doc.size),
        "duration": duration,
        "posted_at": msg.date,
    }


async def index_message(msg, chat_id):
    info = video_info(msg, chat_id)
    return bool(info) and await db.add_video(info)


async def backfill(user_client, chat_id, progress=None):
    """Scan a chat's whole history with the user account. Safe to repeat.
    Returns (messages_scanned, new_videos)."""
    scanned = added = 0
    for flt in (InputMessagesFilterVideo, InputMessagesFilterDocument):
        async for msg in user_client.iter_messages(chat_id, filter=flt):
            scanned += 1
            try:
                if await index_message(msg, chat_id):
                    added += 1
            except Exception:  # noqa: BLE001
                log.exception("Could not index message %s in %s", msg.id, chat_id)
            if progress and scanned % 200 == 0:
                await progress(scanned, added)
    return scanned, added
