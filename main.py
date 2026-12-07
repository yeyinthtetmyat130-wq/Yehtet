import asyncio
import os
from aiohttp import web, ClientSession
import config

async def poll_telegram():
    base_url = f"https://api.telegram.org/bot{config.BOT_TOKEN}"
    offset = 0
    async with ClientSession() as session:
        async with session.get(f"{base_url}/deleteWebhook?drop_pending_updates=false") as r:
            print("deleteWebhook:", await r.text(), flush=True)
        async with session.get(f"{base_url}/getMe") as r:
            print("getMe:", await r.text(), flush=True)
        while True:
            try:
                async with session.get(f"{base_url}/getUpdates?offset={offset}&timeout=25", timeout=35) as r:
                    data = await r.json()
                    for upd in data.get("result", []):
                        offset = upd["update_id"] + 1
                        print("RAW UPDATE:", upd, flush=True)
                        msg = upd.get("message") or upd.get("edited_message")
                        if msg:
                            chat_id = msg["chat"]["id"]
                            text = msg.get("text", "")
                            if text.startswith("/start"):
                                async with session.post(
                                    f"{base_url}/sendMessage",
                                    json={"chat_id": chat_id, "text": "👋 မင်္ဂလာပါ! Bot API နဲ့ အလုပ်လုပ်နေပါပြီ။"},
                                ) as sr:
                                    print("sendMessage:", await sr.text(), flush=True)
            except Exception as e:
                print("Poll error:", repr(e), flush=True)
                await asyncio.sleep(3)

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
    await poll_telegram()

if __name__ == "__main__":
    asyncio.run(main())
