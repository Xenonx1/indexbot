"""Bot commands in private chat, live indexing of new videos, and resumable index jobs."""
import asyncio
import logging
import time

from telethon import events
from telethon import utils as tl_utils
from telethon.tl.types import Chat

import config
import db
import indexer
import inline
from utils import fmt_size

log = logging.getLogger("commands")

HELP_ADMIN = (
    "Inline video search\n\n"
    "Type @{username} followed by words in any chat. Only videos containing all the words (as whole words) are shown.\n"
    "  #tag      exact hashtag, e.g. #hindi or #notitle (videos without a title)\n"
    "  word*     words starting with 'word'\n\n"
    "Admin commands:\n"
    "/add <id or @username> - search inside this chat (the bot must be a member/admin there)\n"
    "/chats - chats being searched\n"
    "/remove <id> - stop searching a chat and delete its videos from the index\n"
    "/index [id] - load OLD videos; continues where it stopped (needs SESSION_STRING)\n"
    "/reindex [id] - rescan from the start and refresh titles/hashtags\n"
    "/rehashtag [id] - rebuild hashtags/search text for one chat or all chats\n"
    "/stop - stop running jobs\n"
    "/check - test whether the bot can read each chat\n"
    "/dedupe - delete duplicate videos (same title and size, even across chats)\n"
    "/dialogs - list chats of the SESSION_STRING account\n"
    "/stats - totals\n"
    "/mode grid|list - how results look"
)
HELP_USER = ("Type @{username} followed by words in any chat to search videos.\n"
             "#tag = exact hashtag, word* = words starting with 'word'.\n"
             "/mode grid|list - how results look")
NEEDS_SESSION = "This needs SESSION_STRING (a user account that is a member of the chat). Add it in Render > Environment."


def register(bot, user, state, username):
    """user: optional second client (user account) used only for scanning old messages.
    Returns an async function that resumes index jobs interrupted by a restart."""

    def is_admin(event):
        return event.sender_id in config.ADMIN_IDS

    def help_text(event):
        return (HELP_ADMIN if is_admin(event) else HELP_USER).format(username=username)

    async def tell_admins(text):
        for admin in config.ADMIN_IDS:
            try:
                await bot.send_message(admin, text)
            except Exception:  # noqa: BLE001
                pass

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

    # ---------- start / help / mode ----------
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
                await event.respond("That is a basic group. Convert it to a supergroup first, then /add it again.")
                return
            chat_id = tl_utils.get_peer_id(entity)
            title = tl_utils.get_display_name(entity)
        except Exception as exc:  # noqa: BLE001
            await event.respond(
                f"Could not open that chat: {exc}\n"
                "Add the bot to the group/channel first (as admin), then try again. "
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
        await event.respond("\n".join(
            f"{r['title']} — {r['chat_id']} — {r['videos']} videos" + (" — indexing" if r["indexing"] else "")
            for r in rows) or "No chats yet. Use /add first.")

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

    @bot.on(events.NewMessage(pattern=r"^/check(@\w+)?$", func=lambda e: e.is_private))
    async def check_cmd(event):
        """For every added chat: can the bot open it, is it a member/admin, can it load videos?"""
        if not is_admin(event):
            return
        rows = await db.list_chats()
        if not rows:
            await event.respond("No chats yet. Use /add first.")
            return
        await event.respond(f"Checking {len(rows)} chat(s) as @{username}...")
        lines = []
        for r in rows:
            cid, name = r["chat_id"], r["title"]
            try:
                peer = await bot.get_input_entity(cid)
            except Exception as exc:  # noqa: BLE001
                lines.append(f"✗ {name} ({cid}): cannot open ({type(exc).__name__})")
                continue
            try:
                perm = await bot.get_permissions(peer, "me")
                status = "admin" if perm.is_admin else "member, not admin"
            except Exception as exc:  # noqa: BLE001
                kind = type(exc).__name__
                status = "NOT a member" if "NotParticipant" in kind else f"status unknown ({kind})"
            sample = await db.sample_msg_ids(cid, 5)
            if not sample:
                lines.append(f"• {name}: {status}, no videos indexed yet")
                continue
            try:
                msgs = await bot.get_messages(peer, ids=sample)
                ok = sum(1 for m in msgs if m is not None and getattr(m, "document", None))
                lines.append(f"{'✓' if ok else '✗'} {name}: {status}, {ok}/{len(sample)} sample videos load")
            except Exception as exc:  # noqa: BLE001
                lines.append(f"✗ {name}: {status}, loading failed ({type(exc).__name__}: {str(exc)[:80]})")
        text = "\n".join(lines)
        for i in range(0, len(text), 3800):
            await event.respond(text[i:i + 3800])

    @bot.on(events.NewMessage(pattern=r"^/dedupe(@\w+)?$", func=lambda e: e.is_private))
    async def dedupe_cmd(event):
        if not is_admin(event):
            return
        removed = await db.dedupe()
        await event.respond(f"Removed {removed} duplicate videos (kept the oldest copy of each).")

    # ---------- admin: old videos (needs the optional user session) ----------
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

    def launch(targets, update, send, edit):
        """Run an index job in the background. Progress is saved in the database, so a restart
        (or /stop) never loses it: the job picks up where it stopped."""
        async def run():
            total = 0
            current = None
            try:
                for chat_id in targets:
                    current = chat_id
                    await db.set_indexing(chat_id, True)
                    last_edit = 0.0

                    async def progress(scanned, added, cid=chat_id):
                        nonlocal last_edit
                        if time.time() - last_edit >= 5:
                            last_edit = time.time()
                            await edit(f"Chat {cid}: scanned {scanned}, new videos {added}...")

                    _, added = await indexer.backfill(user, chat_id, progress, update=update)
                    total += added
                    await db.set_indexing(chat_id, False)
                await send(f"Done. {total} new videos added.")
            except asyncio.CancelledError:
                await send(f"Stopped. {total} new videos added in this run. /index continues from here.")
                raise
            except Exception as exc:  # noqa: BLE001
                log.exception("Backfill failed")
                if current is not None:
                    await db.set_indexing(current, False)
                await send(f"Indexing failed: {exc}")
            finally:
                for chat_id in targets:
                    state["jobs"].pop(chat_id, None)

        task = asyncio.create_task(run())
        for chat_id in targets:
            state["jobs"][chat_id] = task

    async def start_job(event, update):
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
        if update:
            for chat_id in targets:
                await db.reset_checkpoints(chat_id)
        status = await event.respond(
            f"{'Re-indexing' if update else 'Indexing'} {len(targets)} chat(s)... "
            "Progress is saved, so it can be stopped and continued any time.")
        launch(targets, update, status.respond, status.edit)

    @bot.on(events.NewMessage(pattern=r"^/index(@\w+)?(\s+-?\d+)?$", func=lambda e: e.is_private))
    async def index_cmd(event):
        if is_admin(event):
            await start_job(event, update=False)

    @bot.on(events.NewMessage(pattern=r"^/reindex(@\w+)?(\s+-?\d+)?$", func=lambda e: e.is_private))
    async def reindex_cmd(event):
        if is_admin(event):
            await start_job(event, update=True)

    @bot.on(events.NewMessage(pattern=r"^/(?:rehashtag|rehash)(@\w+)?(?:\s+(-?\d+))?$", func=lambda e: e.is_private))
    async def rehashtag_cmd(event):
        if not is_admin(event):
            return
        if not user:
            await event.respond(NEEDS_SESSION)
            return

        arg = event.pattern_match.group(2)
        chats = await db.list_chats()
        by_id = {row["chat_id"]: row for row in chats}
        if arg:
            chat_id = int(arg)
            if chat_id not in by_id:
                await event.respond("That chat is not in the index. Check /chats for its ID.")
                return
            targets = [by_id[chat_id]]
        else:
            targets = chats

        if not targets:
            await event.respond("No chats yet. Use /add first.")
            return
        target_ids = [row["chat_id"] for row in targets]
        if any(chat_id in state["jobs"] for chat_id in target_ids):
            await event.respond("A job is already running for at least one selected chat. Use /stop first.")
            return

        status = await event.respond(
            f"Rebuilding hashtags and searchable text for {len(targets)} chat(s). "
            "Existing video titles and duplicate records will be preserved.")

        async def run_rehashtag():
            totals = {"scanned": 0, "updated": 0, "missing": 0, "skipped": 0}
            failures = []
            current_name = ""
            try:
                for chat in targets:
                    chat_id = chat["chat_id"]
                    current_name = chat["title"] or str(chat_id)
                    last_edit = 0.0

                    async def progress(scanned, updated, missing, skipped, name=current_name):
                        nonlocal last_edit
                        now = time.time()
                        if now - last_edit >= 5:
                            last_edit = now
                            await status.edit(
                                f"Rehashtagging {name}: checked {scanned}, updated {updated}, "
                                f"unavailable {missing}, skipped {skipped}...")

                    try:
                        result = await indexer.rehashtag_existing(user, chat_id, progress)
                        for key in totals:
                            totals[key] += result[key]
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        log.exception("Rehashtag failed for chat %s", chat_id)
                        failures.append(f"{current_name} ({chat_id}): {type(exc).__name__}")

                summary = (
                    "Rehashtagging complete.\n"
                    f"Chats: {len(targets)}\n"
                    f"Videos checked: {totals['scanned']}\n"
                    f"Records updated: {totals['updated']}\n"
                    f"Messages unavailable: {totals['missing']}\n"
                    f"Skipped non-video messages: {totals['skipped']}"
                )
                if failures:
                    summary += "\n\nChats with errors:\n" + "\n".join(failures)
                await status.edit(summary)
            except asyncio.CancelledError:
                await status.edit(
                    "Rehashtagging stopped. "
                    f"Checked {totals['scanned']} videos and updated {totals['updated']} records so far.")
                raise
            finally:
                task = asyncio.current_task()
                for chat_id in target_ids:
                    if state["jobs"].get(chat_id) is task:
                        state["jobs"].pop(chat_id, None)

        task = asyncio.create_task(run_rehashtag())
        for chat_id in target_ids:
            state["jobs"][chat_id] = task

    @bot.on(events.NewMessage(pattern=r"^/stop(@\w+)?$", func=lambda e: e.is_private))
    async def stop_cmd(event):
        if not is_admin(event):
            return
        tasks = set(state["jobs"].values())
        for chat_id in list(state["jobs"]):
            await db.set_indexing(chat_id, False)
        for t in tasks:
            t.cancel()
        state["jobs"].clear()
        await event.respond(f"Stopped {len(tasks)} running job(s).")

    async def resume_jobs():
        """After a restart: continue index jobs that were interrupted."""
        pending = await db.indexing_chats()
        if not pending:
            return
        if not user:
            log.warning("Interrupted index jobs found but SESSION_STRING is not available")
            return
        await tell_admins(f"Restarted. Continuing the interrupted index of {len(pending)} chat(s).")

        async def noop(text):
            pass

        launch(pending, False, tell_admins, noop)

    return resume_jobs
