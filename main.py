import asyncio
import os
import re
from urllib.parse import urlparse, parse_qs
from aiohttp import web, ClientSession
import config
from pyrogram import Client
from pytgcalls import PyTgCalls
from pytgcalls.types import MediaStream
import yt_dlp

COOKIE_FILE = "/tmp/yt_cookies.txt"

PIPED_INSTANCES = [
    "https://pipedapi.kavin.rocks",
    "https://pipedapi.adminforge.de",
    "https://api.piped.private.coffee",
]

INVIDIOUS_INSTANCES = [
    "https://inv.nadeko.net",
    "https://yewtu.be",
    "https://invidious.nerdvpn.de",
]

assistant: Client | None = None
call_py: PyTgCalls | None = None


def prepare_cookie_file() -> str | None:
    raw_cookies = os.environ.get("YT_COOKIES", "").strip()
    if not raw_cookies:
        return None
    with open(COOKIE_FILE, "w", encoding="utf-8") as f:
        f.write(raw_cookies + "\n")
    return COOKIE_FILE


def _extract_video_id(text: str) -> str | None:
    text = text.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", text):
        return text
    if text.startswith(("http://", "https://")):
        parsed = urlparse(text)
        host = (parsed.hostname or "").lower()
        if "youtu.be" in host:
            vid = parsed.path.lstrip("/").split("/")[0]
            if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                return vid
        if "youtube.com" in host or "music.youtube.com" in host:
            qs = parse_qs(parsed.query)
            if "v" in qs and qs["v"]:
                vid = qs["v"][0]
                if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                    return vid
            parts = [p for p in parsed.path.split("/") if p]
            for prefix in ("shorts", "embed", "live", "v"):
                if prefix in parts:
                    idx = parts.index(prefix)
                    if idx + 1 < len(parts) and re.fullmatch(r"[A-Za-z0-9_-]{11}", parts[idx + 1]):
                        return parts[idx + 1]
    return None


def _search_yt_sync(query: str, cookie_path: str | None) -> tuple[str | None, str, str]:
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "nocheckcertificate": True,
    }
    if cookie_path:
        ydl_opts["cookiefile"] = cookie_path

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(f"ytsearch1:{query}", download=False)
        entries = info.get("entries") if isinstance(info, dict) else None
        if entries:
            first = entries[0] or {}
            vid = first.get("id")
            title = first.get("title") or query
            thumbs = first.get("thumbnails") or []
            thumb = first.get("thumbnail") or (thumbs[-1].get("url") if thumbs else "") or ""
            return vid, title, thumb
    return None, query, ""


def _extract_yt_direct(target: str, cookie_path: str | None) -> tuple[str, str, str]:
    clients_to_try = [
        ["android_vr", "web"],
        ["android", "web"],
        ["ios", "web"],
        ["tv_embedded", "web"],
        None,
    ]
    last_err = None

    for clients in clients_to_try:
        ydl_opts = {
            "format": "bestaudio/best",
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "nocheckcertificate": True,
        }
        if cookie_path:
            ydl_opts["cookiefile"] = cookie_path
        if clients:
            ydl_opts["extractor_args"] = {"youtube": {"player_client": clients}}

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(target, download=False)
                if isinstance(info, dict) and "entries" in info and info["entries"]:
                    info = info["entries"][0]
                if not isinstance(info, dict):
                    raise RuntimeError("YouTube info မရရှိပါ")
                title = info.get("title") or "Unknown Track"
                url = info.get("url") or ""
                thumb = info.get("thumbnail") or ""
                if not url and "requested_formats" in info and info["requested_formats"]:
                    url = info["requested_formats"][0].get("url") or ""
                if not url:
                    raise RuntimeError("Audio stream URL မရရှိပါ")
                return title, url, thumb
        except Exception as e:
            last_err = e

    raise last_err if last_err else RuntimeError("YouTube stream ရယူမရပါ")


async def _fetch_from_mirrors(vid: str, fallback_title: str, fallback_thumb: str) -> tuple[str, str, str] | None:
    async with ClientSession() as session:
        for base in PIPED_INSTANCES:
            try:
                async with session.get(f"{base}/streams/{vid}", timeout=12) as resp:
                    if resp.status != 200:
                        continue
                    data = await resp.json()
                    title = data.get("title") or fallback_title
                    thumb = data.get("thumbnailUrl") or fallback_thumb or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                    audio_streams = data.get("audioStreams") or []
                    audio_streams = [s for s in audio_streams if s.get("url")]
                    if audio_streams:
                        audio_streams.sort(key=lambda s: s.get("bitrate") or 0, reverse=True)
                        return title, audio_streams[0]["url"], thumb
            except Exception:
                continue

        for base in INVIDIOUS_INSTANCES:
            try:
                async with session.get(f"{base}/api/v1/videos/{vid}", timeout=12) as resp:
                    if resp.status != 200:
                        continue
                    data = await resp.json()
                    title = data.get("title") or fallback_title
                    thumb = fallback_thumb or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                    formats = data.get("adaptiveFormats") or []
                    audio_fmts = [
                        f for f in formats
                        if str(f.get("type") or "").startswith("audio/") and f.get("url")
                    ]
                    if audio_fmts:
                        audio_fmts.sort(key=lambda f: f.get("bitrate") or 0, reverse=True)
                        return title, audio_fmts[0]["url"], thumb
            except Exception:
                continue

    return None


async def get_stream_info(query: str) -> tuple[str, str, str]:
    cookie_path = prepare_cookie_file()
    yt_target = query if query.startswith(("http://", "https://")) else f"ytsearch1:{query}"
    loop = asyncio.get_running_loop()

    try:
        return await loop.run_in_executor(None, _extract_yt_direct, yt_target, cookie_path)
    except Exception as yt_err:
        vid = _extract_video_id(query)
        title = query
        thumb = ""
        if not vid:
            try:
                vid, title, thumb = await loop.run_in_executor(None, _search_yt_sync, query, cookie_path)
            except Exception:
                vid = None
        if vid:
            mirror_res = await _fetch_from_mirrors(vid, title, thumb)
            if mirror_res:
                return mirror_res
        raise yt_err


async def send_msg(session: ClientSession, base_url: str, chat_id: int, text: str, reply_to: int | None = None):
    payload = {"chat_id": chat_id, "text": text}
    if reply_to:
        payload["reply_to_message_id"] = reply_to
    async with session.post(f"{base_url}/sendMessage", json=payload) as r:
        return await r.json()


async def send_photo(session: ClientSession, base_url: str, chat_id: int, photo_url: str, caption: str, reply_to: int | None = None):
    payload = {"chat_id": chat_id, "photo": photo_url, "caption": caption}
    if reply_to:
        payload["reply_to_message_id"] = reply_to
    async with session.post(f"{base_url}/sendPhoto", json=payload) as r:
        return await r.json()


async def edit_msg(session: ClientSession, base_url: str, chat_id: int, message_id: int, text: str):
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text}
    async with session.post(f"{base_url}/editMessageText", json=payload) as r:
        return await r.json()


async def handle_message(session: ClientSession, base_url: str, msg: dict):
    global call_py
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    chat_type = chat.get("type", "")
    msg_id = msg.get("message_id")
    text = (msg.get("text") or "").strip()

    if not chat_id or not text:
        return

    cmd_part = text.split()[0].lower()
    cmd = cmd_part.split("@")[0]

    if cmd == "/start":
        await send_msg(
            session,
            base_url,
            chat_id,
            "👋 မင်္ဂလာပါ! VC Music Bot အလုပ်လုပ်နေပါပြီ။\n"
            "Group ထဲမှာ VC စတင်ပြီး /play <သီချင်းနာမည်> ရိုက်ထည့်နိုင်ပါတယ်။\n"
            "ရပ်ချင်ရင် /stop လို့ ရိုက်ပါ။",
            reply_to=msg_id,
        )
        return

    if cmd == "/play":
        if chat_type not in ("group", "supergroup"):
            await send_msg(session, base_url, chat_id, "⚠️ /play command ကို Group ထဲမှာသာ သုံးပါ။", reply_to=msg_id)
            return
        parts = text.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            await send_msg(session, base_url, chat_id, "သီချင်းနာမည် ထည့်ရေးပါ — ဥပမာ /play shape of you", reply_to=msg_id)
            return
        query = parts[1].strip()
        sent = await send_msg(session, base_url, chat_id, "🔎 YouTube မှာ သီချင်းရှာနေပါတယ်...", reply_to=msg_id)
        sent_id = (sent.get("result") or {}).get("message_id")
        try:
            title, stream_url, thumb = await get_stream_info(query)
            if not stream_url:
                if sent_id:
                    await edit_msg(session, base_url, chat_id, sent_id, "❌ YouTube stream link မရရှိပါ။")
                return
            if call_py is None:
                raise RuntimeError("PyTgCalls is not initialized")
            await call_py.play(chat_id, MediaStream(stream_url))
            caption = f"🎶 VC ထဲ ဖွင့်နေပါပြီ — {title}"
            if thumb:
                await send_photo(session, base_url, chat_id, thumb, caption, reply_to=msg_id)
            if sent_id:
                await edit_msg(session, base_url, chat_id, sent_id, caption)
        except Exception as e:
            print(f"Play error: {e}", flush=True)
            if sent_id:
                await edit_msg(session, base_url, chat_id, sent_id, f"❌ YouTube ဖွင့်မရပါ: {e}")
        return

    if cmd == "/stop":
        if chat_type not in ("group", "supergroup"):
            return
        try:
            if call_py is None:
                raise RuntimeError("PyTgCalls is not initialized")
            await call_py.leave_call(chat_id)
            await send_msg(session, base_url, chat_id, "⏹ VC ထဲက ထွက်လိုက်ပါပြီ။", reply_to=msg_id)
        except Exception as e:
            await send_msg(session, base_url, chat_id, f"❌ ရပ်မရပါ: {e}", reply_to=msg_id)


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
                        msg = upd.get("message") or upd.get("edited_message")
                        if msg:
                            asyncio.create_task(handle_message(session, base_url, msg))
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
    global assistant, call_py
    await start_web_server()

    assistant = Client(
        name="vc_assistant",
        api_id=config.API_ID,
        api_hash=config.API_HASH,
        session_string=config.STRING_SESSION,
        in_memory=True,
    )
    call_py = PyTgCalls(assistant)

    print("Starting assistant client...", flush=True)
    await assistant.start()
    print("Assistant client started!", flush=True)
    print("Starting PyTgCalls...", flush=True)
    await call_py.start()
    print("VC Music Bot is running...", flush=True)
    await poll_telegram()


if __name__ == "__main__":
    asyncio.run(main())
