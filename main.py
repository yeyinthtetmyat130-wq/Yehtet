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


def _search_video_id_sync(query: str, cookie_path: str | None) -> tuple[str | None, str, str]:
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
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
    ydl_opts = {
        "format": "bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
    }
    if cookie_path:
        ydl_opts["cookiefile"] = cookie_path

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(target, download=False)
        if "entries" in info and info["entries"]:
            info = info["entries"][0]
        title = info.get("title") or "Unknown Track"
        url = info.get("url") or ""
        thumb = info.get("thumbnail") or ""
        if not url and "requested_formats" in info and info["requested_formats"]:
            url = info["requested_formats"][0].get("url") or ""
        if not url:
            raise RuntimeError("Direct yt-dlp stream URL မရရှိပါ")
        return title, url, thumb


async def _fetch_from_stream_api(query: str) -> tuple[str, str, str]:
    api_url = os.environ.get("YT_API_URL", "").strip().rstrip("/")
    api_key = os.environ.get("YT_API_KEY", "").strip()
    if not api_url:
        raise RuntimeError("YT_API_URL မရှိပါ")

    cookie_path = prepare_cookie_file()
    loop = asyncio.get_running_loop()

    vid = _extract_video_id(query)
    fallback_title = query
    fallback_thumb = ""
    if not vid:
        vid, fallback_title, fallback_thumb = await loop.run_in_executor(
            None, _search_video_id_sync, query, cookie_path
        )
    if not vid:
        raise RuntimeError("YouTube video ID ရှာမတွေ့ပါ")

    req_url = f"{api_url}/v1/video/{vid}"
    headers = {"x-secret": api_key} if api_key else {}

    async with ClientSession() as session:
        async with session.get(req_url, headers=headers, timeout=45) as resp:
            if resp.status != 200:
                body = await resp.text()
                raise RuntimeError(f"API HTTP {resp.status}: {body[:100]}")
            data = await resp.json()

    stream_url = (
        data.get("audio_url")
        or data.get("stream_url")
        or data.get("url")
        or data.get("video_url")
        or (data.get("result") or {}).get("audio_url")
        or (data.get("result") or {}).get("url")
        or (data.get("data") or {}).get("audio_url")
        or (data.get("data") or {}).get("url")
        or ""
    )
    title = (
        data.get("title")
        or (data.get("result") or {}).get("title")
        or (data.get("data") or {}).get("title")
        or fallback_title
    )
    thumb = (
        data.get("thumbnail")
        or data.get("thumb")
        or (data.get("result") or {}).get("thumbnail")
        or fallback_thumb
        or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
    )
    if not stream_url:
        raise RuntimeError("API response ထဲမှာ audio_url မပါပါ")
    return title, stream_url, thumb


async def get_stream_info(query: str) -> tuple[str, str, str]:
    api_err = None
    if os.environ.get("YT_API_URL", "").strip():
        try:
            return await _fetch_from_stream_api(query)
        except Exception as e:
            api_err = e
            print(f"API fallback triggered: {e}", flush=True)

    cookie_path = prepare_cookie_file()
    yt_target = query if query.startswith(("http://", "https://")) else f"ytsearch1:{query}"
    loop = asyncio.get_running_loop()
    try:
        return await loop.run_in_executor(None, _extract_yt_direct, yt_target, cookie_path)
    except Exception as direct_err:
        if api_err:
            raise RuntimeError(f"API ({api_err}) & Direct ({direct_err})") from direct_err
        raise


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
