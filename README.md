# Telegram Video Search (inline bot) - v2

Type `@yourbot some words` in any Telegram chat and pick a video. Results come from the channels/groups you add, as a list or a thumbnail grid.

## Searching

- `big buck` : videos whose title, file name or hashtags contain **all** these words (whole words)
- `big bu*` : a trailing `*` also matches words that start with it
- `#hindi` : videos that have exactly this hashtag in their caption. Combine: `#hindi big boss`
- `#notitle` : videos with no caption and no file name (they are shown as "Untitled")

Duplicates (same title + same size) are stored only once, even if the video is in two different groups.

## Updating from the previous version

1. GitHub: replace all files with the ones from this zip (same names, root folder), commit. Render redeploys by itself.
2. The first start upgrades the database once (adds the new columns and the search index, removes duplicates). This can take a minute. Watch the Render logs for `Database ready`.
3. Send `/reindex` once. It rescans your chats and rebuilds titles and hashtags properly (old hashtags were guessed from title words). Progress is saved, so it can be stopped and continued.

## Environment variables (Render)

| Name | Required | What |
|---|---|---|
| API_ID, API_HASH | yes | https://my.telegram.org/apps |
| BOT_TOKEN | yes | from @BotFather |
| DATABASE_URL | yes | Neon connection string |
| ADMIN_ID | yes | numeric Telegram user ID(s), comma separated |
| SESSION_STRING | no | needed only for `/index`, `/reindex`, `/dialogs` |
| PUBLIC_INLINE | no | `true` lets anyone use the inline search |
| LOG_CHANNEL_ID | no | channel where the bot posts "started" |

## Commands

- `/add <id or @username>`, `/chats`, `/remove <id>`
- `/index [id]` loads old videos. It remembers its position: after a restart it continues by itself and tells you; running it later only reads new messages
- `/reindex [id]` rescans from the start and refreshes titles/hashtags
- `/stop`, `/dedupe`, `/stats`, `/dialogs`, `/mode grid|list`

If a search finds videos in a chat the bot cannot read, admins get a result saying which chat to add the bot to as admin.
