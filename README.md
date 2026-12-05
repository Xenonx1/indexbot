# Telegram Video Search (inline bot) - v3

Type `@yourbot some words` in any Telegram chat and pick a video. Results come from the channels/groups you add, as a list or a thumbnail grid.

## Searching

- `big buck` : videos whose title, any caption line, filename or hashtags contain **all** these words (whole words)
- `big bu*` : a trailing `*` also matches words that start with it
- `#hindi` : videos that have exactly this hashtag or derived metadata tag. Combine: `#hindi big boss`
- `#1080p`, `#webdl`, `#x265`, `#2024` : automatic tags inferred from the title, filename and caption
- `#notitle` : videos with no caption and no file name (they are shown as "Untitled")

Search tries exact word matching first. If there are no exact matches, it falls back to partial matching across the full indexed text.

Duplicates (same title + same size) are stored only once, even if the video is in two different groups.

## Updating from the previous version

1. GitHub: replace all files with the ones from this zip (same names, root folder), commit. Render redeploys by itself.
2. The first start upgrades the database once (adds the new columns and the search index, removes duplicates). This can take a minute. Watch the Render logs for `Database ready`.
3. For best results on existing data, send `/rehashtag` once. It refreshes hashtags and searchable text from already-indexed Telegram messages in every tracked chat. It does not change displayed titles or duplicate fingerprints. You can target one group with `/rehashtag -1001234567890`.
4. Use `/reindex` only when you also want to rescan chat history and discover videos that were never added to the database. It refreshes titles and metadata and can take longer.

## Environment variables (Render)

| Name | Required | What |
|---|---|---|
| API_ID, API_HASH | yes | https://my.telegram.org/apps |
| BOT_TOKEN | yes | from @BotFather |
| DATABASE_URL | yes | Neon connection string |
| ADMIN_ID | yes | numeric Telegram user ID(s), comma separated |
| SESSION_STRING | no | needed for `/index`, `/reindex`, `/rehashtag`, `/dialogs` |
| PUBLIC_INLINE | no | `true` lets anyone use the inline search |
| LOG_CHANNEL_ID | no | channel where the bot posts "started" |

## Commands

- `/add <id or @username>`, `/chats`, `/remove <id>`
- `/index [id]` loads old videos. It remembers its position: after a restart it continues by itself and tells you; running it later only reads new messages
- `/reindex [id]` rescans from the start and refreshes titles/metadata
- `/rehashtag [id]` refreshes hashtags and searchable text for one chat or all tracked chats (`/rehash` is an alias)
- `/stop`, `/dedupe`, `/stats`, `/dialogs`, `/mode grid|list`

If a search finds videos in a chat the bot cannot read, admins get a result saying which chat to add the bot to as admin.
