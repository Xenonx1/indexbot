"""Inline mode: type @yourbot words in any chat and pick a video."""
import asyncio
import logging
import time
from collections import defaultdict

from telethon import events, types
from telethon import utils as tl_utils

import config
import db
from utils import fmt_dur, fmt_size

log = logging.getLogger("inline")

PAGE = 40            # results per page (Telegram allows up to 50)
DOC_TTL = 600        # seconds a fresh document reference is reused
FETCH_TIMEOUT = 10    # seconds to wait for Telegram before answering with what we have

_doc_cache = {}      # (chat_id, msg_id) -> (time, InputDocument)
_peer_cache = {}     # chat_id -> input peer
_grid_cache = {}     # user_id -> bool


def allowed(user_id):
    return config.PUBLIC_INLINE or user_id in config.ADMIN_IDS


async def get_grid(user_id):
    if user_id not in _grid_cache:
        _grid_cache[user_id] = await db.get_grid(user_id)
    return _grid_cache[user_id]


async def set_grid(user_id, grid):
    _grid_cache[user_id] = grid
    await db.set_grid(user_id, grid)


async def _fresh_documents(bot, rows, found, problems):
    """The bot fetches each video message itself, so the file reference is valid for the bot.
    Fills found {video_id: InputDocument} and problems {chat_id: short reason} for chats it cannot load."""
    now = time.time()
    need = defaultdict(list)
    for r in rows:
        hit = _doc_cache.get((r["chat_id"], r["msg_id"]))
        if hit and now - hit[0] < DOC_TTL:
            found[r["id"]] = hit[1]
        else:
            need[r["chat_id"]].append(r)

    async def fetch(chat_id, items):
        try:
            peer = _peer_cache.get(chat_id)
            if peer is None:
                peer = _peer_cache[chat_id] = await bot.get_input_entity(chat_id)
            msgs = await bot.get_messages(peer, ids=[i["msg_id"] for i in items])
        except Exception as exc:  # noqa: BLE001
            log.warning("Cannot read chat %s (is this bot a member/admin there?): %s: %s",
                        chat_id, type(exc).__name__, exc)
            _peer_cache.pop(chat_id, None)
            problems[chat_id] = type(exc).__name__.replace("Error", "")
            return
        gone = []
        any_ok = any(m is not None and getattr(m, "document", None) for m in msgs)
        for item, msg in zip(items, msgs):
            if msg is not None and getattr(msg, "document", None):
                doc = tl_utils.get_input_document(msg.document)
                _doc_cache[(chat_id, item["msg_id"])] = (time.time(), doc)
                found[item["id"]] = doc
            elif any_ok:
                gone.append(item["id"])  # the chat is readable, so this message was deleted
        if gone:
            await db.delete_by_ids(gone)
        if not any_ok:
            log.warning("Chat %s: the chat opened but none of %s video messages were found", chat_id, len(items))
            problems[chat_id] = "messages not found"

    await asyncio.gather(*(fetch(c, items) for c, items in need.items()))
    if len(_doc_cache) > 3000:
        _doc_cache.clear()


def _description(row):
    tags = " ".join("#" + t for t in list(row["hashtags"])[:3])
    parts = [fmt_dur(row["duration"]), fmt_size(row["size"]), row["chat_title"] or "", tags]
    return " · ".join(p for p in parts if p)


def _notice(title, text):
    return types.InputBotInlineResult(
        id="notice", type="article", title=title, description=text,
        send_message=types.InputBotInlineMessageText(message=f"{title}\n{text}", no_webpage=True))


def register(bot):
    @bot.on(events.InlineQuery())
    async def on_inline(event):
        user_id = event.sender_id
        try:
            await _answer(bot, event, user_id)
        except Exception:  # noqa: BLE001
            log.exception("Inline query %r failed", event.text)
            try:
                await event.answer([], cache_time=0, private=True,
                                   switch_pm="Error, tap to see help", switch_pm_param="help")
            except Exception:  # noqa: BLE001
                pass


async def _answer(bot, event, user_id):
    if not allowed(user_id):
        await event.answer([], cache_time=300, private=True,
                           switch_pm="This bot is private", switch_pm_param="private")
        return
    try:
        offset = max(int(event.offset or 0), 0)
    except ValueError:
        offset = 0

    rows, more = await db.search(event.text, PAGE, offset)
    found, problems = {}, {}
    try:
        await asyncio.wait_for(_fresh_documents(bot, rows, found, problems), FETCH_TIMEOUT)
    except asyncio.TimeoutError:
        log.warning("Telegram was slow for query %r, answering with %s of %s results", event.text, len(found), len(rows))
    grid = await get_grid(user_id)

    results = []
    for r in rows:
        doc = found.get(r["id"])
        if doc is None:
            continue
            
        # Determine format. Telegram strict-checks MIME types on 'video' results.
        # MKVs and AVIs must be sent as 'document' rather than 'video' to prevent API crashes.
        title_lower = (r["title"] or "").lower()
        res_type = "document" if ".mkv" in title_lower or ".avi" in title_lower else "video"

        results.append(types.InputBotInlineResultDocument(
            id=f"v{r['id']}",
            type=res_type,
            document=doc,
            send_message=types.InputBotInlineMessageMediaAuto(message=r["title"][:1000], entities=None),
            title=r["title"],
            description=_description(r),
        ))

    notice_only = False
    if rows and not results and user_id in config.ADMIN_IDS:
        reasons = {}
        for r in rows:
            if r["chat_id"] in problems:
                reasons[r["chat_id"]] = f"{r['chat_title'] or r['chat_id']} ({problems[r['chat_id']]})"
        if reasons:
            results = [_notice(f"{len(rows)} matches, but their videos can't be loaded",
                               "; ".join(reasons.values()) + ". Send /check to the bot.")]
            notice_only = True
            log.warning("Query %r: %s matches but cannot load from: %s", event.text, len(rows), list(reasons.values()))

    switch_text = "Switch to list view" if grid else "Switch to grid view"
    await event.answer(
        results,
        cache_time=5,
        private=True,
        gallery=grid and bool(found),
        next_offset=str(offset + PAGE) if more and not notice_only else None,
        switch_pm=None if offset else switch_text,
        switch_pm_param="" if offset else ("list" if grid else "grid"),
    )
