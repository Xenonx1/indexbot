"""Bot commands in private chat, and live indexing of new videos."""
import asyncio
import logging

from telethon import events
from telethon.tl.types import Chat
from telethon import utils as tl_utils

import config
import db
import indexer
import inline
from utils import fmt_size

log = logging.getLogger("commands")

HELP_ADMIN = (
    "Inline video search\n\n"
    "Type @{username} followed by words in any chat. Only videos that contain all the words are shown.\n\n"
    "Admin commands:\n"
    "/add <id or @username> - search inside this chat (the bot must be a member/admin there)\n"
    "/chats - chats being searched\n"
    "/remove <id> - stop searching a chat and delete its videos from the index\n"
    "/index [id] - load OLD videos (needs SESSION_STRING)\n"
    "/stop - stop a running /index\n"
    "/dialogs - list chats of the SESSION_STRING account (needs SESSION_STRING)\n"
    "/stats - totals\n"
    "/mode grid|list - how results look"
)
HELP_USER = "Type @{username} followed by words in any chat to search videos.\n/mode grid|list - how results look"


def register(bot, user, state, username):
    """user: optional second client (user account) used only for old-video indexing."""

    def is_admin(event):
        return event.sender_id in config.ADMIN_IDS

    def help_text(event):
        return (HELP_ADMIN if is_admin(event) else HELP_USER).format(username=username)

    # ---------- live indexing: every new video posted in an added chat ----------
    @bot.on(events.NewMessage(func=lambda e: e.chat_id in state["chat_ids"]))
    async def on_new_message(event):
        try:
            if await indexer.index_message(event.message, event.chat_id):
                log.info("Indexed new video %s/%s", event.chat_id, event.message.id)
        except Exception:  # noqa: BLE001
            log.exception("Live indexing failed")

    @bot.on(events.MessageDeleted(func=lambda e: e.chat_id in state["chat_ids"]))
    async def on_deleted(event):
        try:
            await db.delete_messages(event.chat_id, event.deleted_ids)
        except Exception:  # noqa: BLE001
            log.exception("Delete sync failed")

    # ---------- start / mode ----------
    @bot.on(events.NewMessage(pattern=r"^/start(@\w+)?(?:\s+(\w+))?$", func=lambda e: e.is_private))
    async def start_cmd(event):
        param = (event.pattern_match.group(2) or "").lower()
        if not inline.allowed(event.sender_id):
            await event.respond("This bot is private.")
            return
        if param in ("grid", "list"):
            await inline.set_grid(event.sender_id, param == "grid")
            await event.respond(f"Done: results will show as a {param}. Go back to your chat and search again.")
            return
        await event.respond(help_text(event))

    @bot.on(events.NewMessage(pattern=r"^/help(@\w+)?$", func=lambda e: e.is_private))
    async def help_cmd(event):
        if inline.allowed(event.sender_id):
            await event.respond(help_text(event))

    @bot.on(events.NewMessage(pattern=r"^/mode(@\w+)?\s+(grid|list)$", func=lambda e: e.is_private))
    async def mode_cmd(event):
        if not inline.allowed(event.sender_id):
            return
        mode = event.pattern_match.group(2)
        await inline.set_grid(event.sender_id, mode == "grid")
        await event.respond(f"Done: results will show as a {mode}.")

    # ---------- admin: chats ----------
    @bot.on(events.NewMessage(pattern=r"^/add(@\w+)?\s+(.+)$", func=lambda e: e.is_private))
    async def add_cmd(event):
        if not is_admin(event):
            return
        arg = event.pattern_match.group(2).strip()
        target = int(arg) if arg.lstrip("-").isdigit() else arg
        try:
            entity = await bot.get_entity(target)
            if isinstance(entity, Chat):
                await event.respond("That is a basic group. Convert it to a supergroup first "
                                    "(Group settings > Chat history visible, or add a public link), then /add it again.")
                return
            chat_id = tl_utils.get_peer_id(entity)
            title = tl_utils.get_display_name(entity)
        except Exception as exc:  # noqa: BLE001
            await event.respond(
                f"Could not open that chat: {exc}\n"
                "Add the bot to the group/channel first (as admin for channels), then try again. "
                "Use the full ID like -1001234567890.")
            return
        await db.add_chat(chat_id, title)
        state["chat_ids"].add(chat_id)
        extra = f"Use /index {chat_id} to load old videos." if user else \
            "New videos are indexed automatically. (Old videos need SESSION_STRING and /index.)"
        await event.respond(f"Added: {title} ({chat_id})\n{extra}")

    @bot.on(events.NewMessage(pattern=r"^/chats(@\w+)?$", func=lambda e: e.is_private))
    async def chats_cmd(event):
        if not is_admin(event):
            return
        rows = await db.list_chats()
        await event.respond("\n".join(f"{r['title']} — {r['chat_id']} — {r['videos']} videos" for r in rows)
                            or "No chats yet. Use /add first.")

    @bot.on(events.NewMessage(pattern=r"^/remove(@\w+)?\s+(-?\d+)$", func=lambda e: e.is_private))
    async def remove_cmd(event):
        if not is_admin(event):
            return
        chat_id = int(event.pattern_match.group(2))
        job = state["jobs"].pop(chat_id, None)
        if job:
            job.cancel()
        deleted = await db.remove_chat(chat_id)
        state["chat_ids"].discard(chat_id)
        await event.respond(f"Removed chat {chat_id} and {deleted} videos from the index.")

    @bot.on(events.NewMessage(pattern=r"^/stats(@\w+)?$", func=lambda e: e.is_private))
    async def stats_cmd(event):
        if not is_admin(event):
            return
        s = await db.stats()
        await event.respond(f"{s['videos']} videos in {s['chats']} chats, {fmt_size(s['bytes'])} total.")

    # ---------- admin: old videos (needs the optional user session) ----------
    NEEDS_SESSION = "This needs SESSION_STRING (a user account that is a member of the chat). Add it in Render > Environment."

    @bot.on(events.NewMessage(pattern=r"^/dialogs(@\w+)?$", func=lambda e: e.is_private))
    async def dialogs_cmd(event):
        if not is_admin(event):
            return
        if not user:
            await event.respond(NEEDS_SESSION)
            return
        lines = []
        async for d in user.iter_dialogs(limit=300):
            if d.is_group or d.is_channel:
                lines.append(f"{d.name} — {d.id}")
        text = "\n".join(lines) or "No groups or channels found."
        for i in range(0, len(text), 3800):
            await event.respond(text[i:i + 3800])

    @bot.on(events.NewMessage(pattern=r"^/index(@\w+)?(\s+-?\d+)?$", func=lambda e: e.is_private))
    async def index_cmd(event):
        if not is_admin(event):
            return
        if not user:
            await event.respond(NEEDS_SESSION)
            return
        arg = event.pattern_match.group(2)
        targets = [int(arg)] if arg else [r["chat_id"] for r in await db.list_chats()]
        if not targets:
            await event.respond("No chats yet. Use /add first.")
            return
        if any(t in state["jobs"] for t in targets):
            await event.respond("An index job is already running. Use /stop first.")
            return
        status = await event.respond(f"Indexing {len(targets)} chat(s)... this can take a while.")

        async def run():
            total = 0
            try:
                for chat_id in targets:
                    async def progress(scanned, added, cid=chat_id):
                        try:
                            await status.edit(f"Chat {cid}: scanned {scanned}, new videos {added}...")
                        except Exception:  # noqa: BLE001
                            pass
                    _, added = await indexer.backfill(user, chat_id, progress)
                    total += added
                await status.respond(f"Done. {total} new videos added.")
            except asyncio.CancelledError:
                await status.respond(f"Stopped. {total} new videos added so far.")
                raise
            except Exception as exc:  # noqa: BLE001
                log.exception("Backfill failed")
                await status.respond(f"Indexing failed: {exc}")
            finally:
                for chat_id in targets:
                    state["jobs"].pop(chat_id, None)

        task = asyncio.create_task(run())
        for chat_id in targets:
            state["jobs"][chat_id] = task

    @bot.on(events.NewMessage(pattern=r"^/stop(@\w+)?$", func=lambda e: e.is_private))
    async def stop_cmd(event):
        if not is_admin(event):
            return
        tasks = set(state["jobs"].values())
        for t in tasks:
            t.cancel()
        state["jobs"].clear()
        await event.respond(f"Stopped {len(tasks)} job(s).")
