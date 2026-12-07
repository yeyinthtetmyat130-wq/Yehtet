import asyncio
import os
from aiohttp import web

try:
    asyncio.get_running_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

import config
from pyrogram import Client, filters, idle
from pyrogram.handlers import MessageHandler

os.makedirs("/tmp/bot_session", exist_ok=True)

app = Client(
    name="/tmp/bot_session/vc_bot",
    api_id=config.API_ID,
    api_hash=config.API_HASH,
    bot_token=config.BOT_TOKEN,
    workers=2,
)

async def on_any_message(_, message):
    print(
        f"GOT MSG: chat={message.chat.id} from={message.from_user.id if message.from_user else None} text={message.text!r}",
        flush=True,
    )
    if message.text and message.text.startswith("/start"):
        await message.reply_text("Test reply OK! Bot is receiving updates.")

app.add_handler(MessageHandler(on_any_message, filters.incoming))

async def start_web_server():
    web_app = web.Application()
    web_app.router.add_get("/", lambda request: web.Response(text="Bot is alive!"))
    runner = web.AppRunner(web_app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    print(f"Web server started on port {port}", flush=True)

async def main():
    await start_web_server()
    print("Starting test bot...", flush=True)
    await app.start()
    me = await app.get_me()
    print(f"Connected as @{me.username} ({me.id})", flush=True)
    print("Test Bot is listening...", flush=True)
    await idle()
    await app.stop()

if __name__ == "__main__":
    asyncio.run(main())
