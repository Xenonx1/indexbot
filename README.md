# Telegram Video Search (inline bot)

Type `@yourbot some words` in any Telegram chat and pick a video. Only videos whose title, file name or hashtags contain **all** the words (as whole words) are shown. Results come from the channels/groups you add. They show with a thumbnail, as a list or as a grid.

## 1. Telegram setup (once)

1. @BotFather > `/mybots` > your bot > Bot Settings > **Inline Mode** > Turn on (set any placeholder, e.g. "search videos").
2. Add the bot to every **channel (as admin)** and **group/supergroup** you want to search. For groups: make it admin, or in BotFather set Group Privacy to *Disabled*.
3. Basic groups are not supported; convert them to supergroups.

## 2. Environment variables (Render)

| Name | Required | What |
|---|---|---|
| API_ID | yes | https://my.telegram.org/apps |
| API_HASH | yes | same page |
| BOT_TOKEN | yes | from @BotFather |
| DATABASE_URL | yes | Neon connection string, copy it as is |
| ADMIN_ID | yes | your numeric Telegram user ID (get it from @userinfobot). Several: `111,222` |
| SESSION_STRING | no | only for `/index` (loading OLD videos). A user account that is a member of the chats. The bot never asks for it otherwise |
| PUBLIC_INLINE | no | `true` lets anyone use the inline search. Default: only admins |
| LOG_CHANNEL_ID | no | channel where the bot posts "started" |

## 3. Deploy

1. GitHub: delete all old files in the repo (including any old `.github/workflows` file that runs the bot), upload the files from this zip, commit.
2. Render > **New > Blueprint** > pick the repo. Render reads `render.yaml` and asks for the 5 required variables. Free plan.
   Add the optional ones later in the service's Environment tab.
3. Keep the free plan awake: create a monitor on uptimerobot.com for `https://YOUR-SERVICE.onrender.com/health`, every 5 minutes.

## 4. Use

Send to the bot in private chat:

- `/add -1001234567890` (or `/add @channelusername`): search inside this chat. New videos are indexed automatically
- `/index`: load old videos (needs SESSION_STRING). Run again any time, duplicates are skipped
- `/dialogs`: list chat IDs of the SESSION_STRING account
- `/chats`, `/remove <id>`, `/stats`, `/stop`
- `/mode grid` or `/mode list`: result layout. The "Switch to grid/list view" button at the top of the inline results does the same

Then in any chat: `@yourbot words`.
