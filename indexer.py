import os
import json
import html
import asyncio
from datetime import datetime
from telethon import TelegramClient
from telethon.sessions import StringSession
import yake

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
STRING_SESSION = os.environ["STRING_SESSION"]
TARGET_STRING = os.environ["TARGET_STRING"]

MESSAGE_LIMIT = int(os.environ.get("MESSAGE_LIMIT", 100000000))

def parse_targets(target_str):
    targets = []
    for item in target_str.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            targets.append(int(item))
        except ValueError:
            targets.append(item)
    return targets

async def scrape_chats():
    targets = parse_targets(TARGET_STRING)
    kw_extractor = yake.KeywordExtractor(lan="en", n=2, dedupLim=0.9, top=5)
    indexed_messages = []

    async with TelegramClient(StringSession(STRING_SESSION), API_ID, API_HASH) as client:
        for target in targets:
            try:
                entity = await client.get_entity(target)
                chat_title = getattr(entity, "title", str(target))
                chat_username = getattr(entity, "username", None)
                
                if chat_username:
                    base_url = f"https://t.me/{chat_username}"
                else:
                    clean_id = str(entity.id)
                    if clean_id.startswith("-100"):
                        clean_id = clean_id[4:]
                    base_url = f"https://t.me/c/{clean_id}"

                print(f"Indexing: {chat_title} ({target})...")

                async for message in client.iter_messages(entity, limit=MESSAGE_LIMIT):
                    text = message.text or message.message or ""
                    if not text.strip():
                        continue

                    keywords = [kw[0] for kw in kw_extractor.extract_keywords(text)]

                    indexed_messages.append({
                        "id": message.id,
                        "chat": chat_title,
                        "date": message.date.strftime("%Y-%m-%d %H:%M UTC"),
                        "text": text,
                        "keywords": keywords,
                        "url": f"{base_url}/{message.id}"
                    })

            except Exception as e:
                print(f"Error indexing {target}: {e}")

    return indexed_messages

def generate_html(messages):
    os.makedirs("public", exist_ok=True)
    json_data = json.dumps(messages, ensure_ascii=False).replace("</", "<\\/")
    generated_at = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")

    html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Telegram Chat Index</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; max-width: 900px; margin: 0 auto; padding: 20px; background: #0f172a; color: #f8fafc; }}
        header {{ margin-bottom: 20px; border-bottom: 1px solid #334155; padding-bottom: 15px; }}
        input[type="text"] {{ width: 100%; padding: 12px 16px; font-size: 16px; border-radius: 8px; border: 1px solid #475569; background: #1e293b; color: #fff; box-sizing: border-box; }}
        input[type="text"]:focus {{ outline: none; border-color: #38bdf8; }}
        .stats {{ font-size: 13px; color: #94a3b8; margin-top: 8px; }}
        .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 16px; margin-bottom: 12px; }}
        .meta {{ display: flex; justify-content: space-between; font-size: 12px; color: #94a3b8; margin-bottom: 8px; }}
        .chat-badge {{ background: #0284c7; color: #fff; padding: 2px 8px; border-radius: 4px; font-weight: 600; }}
        .text {{ white-space: pre-wrap; line-height: 1.5; font-size: 14px; margin-bottom: 10px; word-break: break-word; }}
        .keywords {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }}
        .kw {{ background: #334155; color: #38bdf8; font-size: 11px; padding: 2px 8px; border-radius: 12px; cursor: pointer; }}
        .kw:hover {{ background: #475569; }}
        a.link {{ color: #38bdf8; text-decoration: none; font-size: 13px; font-weight: 500; }}
        a.link:hover {{ text-decoration: underline; }}
    </style>
</head>
<body>
    <header>
        <h2>Telegram Search Index</h2>
        <input type="text" id="searchInput" placeholder="Search messages, chats, or keywords..." autofocus>
        <div class="stats" id="stats">Loading...</div>
    </header>
    <div id="results"></div>

    <script>
        const messages = {json_data};
        const searchInput = document.getElementById('searchInput');
        const resultsDiv = document.getElementById('results');
        const statsDiv = document.getElementById('stats');

        function escapeHtml(str) {{
            return str.replace(/[&<>"']/g, m => ({{ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }}[m]));
        }}

        function setSearch(term) {{
            searchInput.value = term;
            render(term);
        }}

        function render(query = '') {{
            const q = query.toLowerCase().trim();
            const filtered = q ? messages.filter(m => 
                m.text.toLowerCase().includes(q) || 
                m.chat.toLowerCase().includes(q) || 
                m.keywords.some(k => k.toLowerCase().includes(q))
            ) : messages;

            statsDiv.textContent = `Showing ${{filtered.length}} of ${{messages.length}} indexed messages • Last updated: {generated_at}`;

            resultsDiv.innerHTML = filtered.slice(0, 100).map(m => `
                <div class="card">
                    <div class="meta">
                        <span class="chat-badge">${{escapeHtml(m.chat)}}</span>
                        <span>${{escapeHtml(m.date)}}</span>
                    </div>
                    <div class="text">${{escapeHtml(m.text)}}</div>
                    <div class="keywords">
                        ${{m.keywords.map(k => `<span class="kw" onclick="setSearch('${{escapeHtml(k)}}')">#${{escapeHtml(k)}}</span>`).join('')}}
                    </div>
                    <a class="link" href="${{m.url}}" target="_blank" rel="noopener">Open in Telegram ↗</a>
                </div>
            `).join('');
        }}

        searchInput.addEventListener('input', e => render(e.target.value));
        render();
    </script>
</body>
</html>"""

    with open("public/index.html", "w", encoding="utf-8") as f:
        f.write(html_content)
    print(f"Generated public/index.html with {len(messages)} messages.")

if __name__ == "__main__":
    data = asyncio.run(scrape_chats())
    generate_html(data)
