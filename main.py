import asyncio
import os
from aiohttp import web

try:
    asyncio.get_running_loop()
except RuntimeError:
    asyncio.set_event_loop(asyncio.new_event_loop())

import config
from pyrogram import Client, filters, idle
from pytgcalls import PyTgCalls
from pytgcalls.types import MediaStream
import yt_dlp

app = Client(
    name="vc_bot",
    api_id=config.API_ID,
    api_hash=config.API_HASH,
    bot_token=config.BOT_TOKEN,
    in_memory=True,
)

assistant = Client(
    name="vc_assistant",
    api_id=config.API_ID,
    api_hash=config.API_HASH,
    session_string=config.STRING_SESSION,
    in_memory=True,
)

call_py = PyTgCalls(assistant)

YDL_OPTS = {
    "format": "bestaudio/best",
    "quiet": True,
    "noplaylist": True,
    "default_search": "ytsearch",
}

def get_stream_url(query: str) -> tuple[str, str]:
    with yt_dlp.YoutubeDL(YDL_OPTS) as ydl:
        info = ydl.extract_info(query, download=False)
        if "entries" in info and info["entries"]:
            info = info["entries"][0]
        title = info.get("title", "Unknown Track")
        url = info.get("url")
        return title, url

@app.on_message(filters.command("start"))
async def start_cmd(_, message):
    print(f"Received /start from {message.from_user.id if message.from_user else 'unknown'}", flush=True)
    await message.reply_text(
        "👋 မင်္ဂလာပါ! VC Music Bot အလုပ်လုပ်နေပါပြီ။\n"
        "Group ထဲမှာ VC စတင်ပြီး `/play <သီချင်းနာမည်>` လို့ ရိုက်ထည့်ပြီး သီချင်းဖွင့်နိုင်ပါတယ်။"
    )

@app.on_message(filters.command("play") & filters.group)
async def play_cmd(_, message):
    print(f"Received /play in {message.chat.id}: {message.text}", flush=True)
    if len(message.command) < 2:
        await message.reply_text("သီချင်းနာမည် ထည့်ရေးပါ — ဥပမာ `/play shape of you`")
        return
    query = " ".join(message.command[1:])
    status_msg = await message.reply_text("🔎 သီချင်းရှာနေပါတယ်...")
    try:
        loop = asyncio.get_running_loop()
        title, stream_url = await loop.run_in_executor(None, get_stream_url, query)
        if not stream_url:
            await status_msg.edit_text("❌ Stream link မရရှိပါ။")
            return
        await call_py.play(message.chat.id, MediaStream(stream_url))
        await status_msg.edit_text(f"🎶 VC ထဲ ဖွင့်နေပါပြီ — **{title}**")
    except Exception as e:
        print(f"Play error: {e}", flush=True)
        await status_msg.edit_text(f"❌ ဖွင့်မရပါ: `{e}`")

@app.on_message(filters.command("stop") & filters.group)
async def stop_cmd(_, message):
    try:
        await call_py.leave_call(message.chat.id)
        await message.reply_text("⏹ VC ထဲက ထွက်လိုက်ပါပြီ။")
    except Exception as e:
        await message.reply_text(f"❌ ရပ်မရပါ: `{e}`")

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
    print("Starting bot client...", flush=True)
    await app.start()
    me = await app.get_me()
    print(f"Bot client started as @{me.username} ({me.id})!", flush=True)
    print("Starting assistant client...", flush=True)
    await assistant.start()
    print("Assistant client started!", flush=True)
    print("Starting PyTgCalls...", flush=True)
    await call_py.start()
    print("VC Music Bot is running...", flush=True)
    await idle()
    await app.stop()
    await assistant.stop()

if __name__ == "__main__":
    asyncio.run(main())
