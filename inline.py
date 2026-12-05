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

PAGE = 30            # target results per page (Telegram allows up to 50)
MAX_SCAN = 150       # max DB rows scanned per inline call to stay within inline timeout
DOC_TTL = 600        # seconds a fresh document reference is reused
FETCH_TIMEOUT = 8    # seconds to wait for Telegram before answering with what we have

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


def _build_inline_result(row, doc):
    title_lower = (row["title"] or "").lower()
    res_type = "document" if ".mkv" in title_lower or ".avi" in title_lower else "video"
    return types.InputBotInlineResultDocument(
        id=f"v{row['id']}",
        type=res_type,
        document=doc,
        send_message=types.InputBotInlineMessageMediaAuto(message=row["title"][:1000], entities=None),
        title=row["title"],
        description=_description(row),
    )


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
        start_offset = max(int(event.offset or 0), 0)
    except ValueError:
        start_offset = 0

    cur_offset = start_offset
    scanned = 0
    more = False
    found, problems = {}, {}
    playable_rows = []
    seen_ids = set()

    while len(playable_rows) < PAGE and scanned < MAX_SCAN:
        batch_rows, batch_more = await db.search(event.text, PAGE, cur_offset)
        more = batch_more
        if not batch_rows:
            break

        cur_offset += len(batch_rows)
        scanned += len(batch_rows)

        try:
            await asyncio.wait_for(_fresh_documents(bot, batch_rows, found, problems), FETCH_TIMEOUT)
        except asyncio.TimeoutError:
            log.warning("Telegram was slow for query %r, answering with %s results so far",
                        event.text, len(playable_rows))
            break

        for r in batch_rows:
            if r["id"] in seen_ids:
                continue
            if found.get(r["id"]) is not None:
                seen_ids.add(r["id"])
                playable_rows.append(r)
                if len(playable_rows) == PAGE:
                    break

        if not batch_more:
            break

    grid = await get_grid(user_id)
    results = [_build_inline_result(r, found[r["id"]]) for r in playable_rows]

    notice_only = False
    if not results and scanned > 0 and problems and user_id in config.ADMIN_IDS:
        reasons = {
            cid: f"{cid} ({reason})"
            for cid, reason in problems.items()
        }
        # Prefer human-readable chat titles when available
        for r in playable_rows:
            reasons.pop(r["chat_id"], None)
        if reasons:
            results = [_notice(f"{scanned} matches checked, but their videos can't be loaded",
                               "; ".join(reasons.values()) + ". Send /check to the bot.")]
            notice_only = True
            log.warning("Query %r: %s checked, cannot load from: %s",
                        event.text, scanned, list(reasons.values()))

    has_next = (len(playable_rows) == PAGE and more) or (more and scanned >= MAX_SCAN)
    next_offset = str(cur_offset) if (has_next and not notice_only) else None

    switch_text = "Switch to list view" if grid else "Switch to grid view"
    await event.answer(
        results,
        cache_time=5,
        private=True,
        gallery=grid and bool(results),
        next_offset=next_offset,
        switch_pm=None if start_offset else switch_text,
        switch_pm_param="" if start_offset else ("list" if grid else "grid"),
    )
