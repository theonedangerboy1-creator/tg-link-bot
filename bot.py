import os
import asyncio
import logging
import uuid
import json
from pathlib import Path
from datetime import datetime

from telegram import Update
from telegram.ext import ApplicationBuilder, MessageHandler, CommandHandler, ContextTypes, filters

from aiohttp import web

# ── Config ────────────────────────────────────────────────────────────────────
BOT_TOKEN   = os.environ["BOT_TOKEN"]
BASE_URL    = os.environ["BASE_URL"].rstrip("/")   # e.g. https://yourapp.up.railway.app
PORT        = int(os.environ.get("PORT", 8080))
FILES_DIR   = Path("files")
DB_FILE     = Path("files_db.json")

FILES_DIR.mkdir(exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

# ── Tiny JSON "database" ──────────────────────────────────────────────────────
def load_db() -> dict:
    if DB_FILE.exists():
        return json.loads(DB_FILE.read_text())
    return {}

def save_db(db: dict):
    DB_FILE.write_text(json.dumps(db, indent=2))

# ── Telegram handlers ─────────────────────────────────────────────────────────
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 *File Link Generator Bot*\n\n"
        "Send me any file, video, or document and I'll give you a *direct web download link*.\n\n"
        "Just drop the file here! ✈️",
        parse_mode="Markdown"
    )

async def handle_file(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message

    # Pick whichever file type was sent
    file_obj = (
        msg.document
        or msg.video
        or msg.audio
        or msg.voice
        or (msg.photo[-1] if msg.photo else None)
    )

    if not file_obj:
        await msg.reply_text("⚠️ Please send a file, video, audio, or photo.")
        return

    # Resolve filename
    original_name = getattr(file_obj, "file_name", None) or f"file_{file_obj.file_unique_id}"
    ext = Path(original_name).suffix or ""
    file_id_str = str(uuid.uuid4())
    save_name   = file_id_str + ext
    save_path   = FILES_DIR / save_name

    await msg.reply_text("⏳ Downloading your file, please wait...")

    tg_file = await ctx.bot.get_file(file_obj.file_id)
    await tg_file.download_to_drive(save_path)

    # Persist metadata
    db = load_db()
    db[file_id_str] = {
        "original_name": original_name,
        "save_name":     save_name,
        "size_bytes":    save_path.stat().st_size,
        "uploaded_at":   datetime.utcnow().isoformat(),
        "telegram_user": msg.from_user.id,
    }
    save_db(db)

    download_url = f"{BASE_URL}/download/{file_id_str}"
    size_mb = save_path.stat().st_size / (1024 * 1024)

    await msg.reply_text(
        f"✅ *File ready!*\n\n"
        f"📄 *Name:* `{original_name}`\n"
        f"📦 *Size:* `{size_mb:.2f} MB`\n\n"
        f"🔗 *Download Link:*\n{download_url}\n\n"
        f"_Share this link with anyone — no Telegram needed!_",
        parse_mode="Markdown"
    )
    log.info("Served %s → %s", original_name, download_url)

# ── Web server (aiohttp) ───────────────────────────────────────────────────────
async def web_download(request: web.Request):
    file_id = request.match_info["file_id"]
    db = load_db()

    if file_id not in db:
        raise web.HTTPNotFound(reason="File not found or expired.")

    meta      = db[file_id]
    file_path = FILES_DIR / meta["save_name"]

    if not file_path.exists():
        raise web.HTTPNotFound(reason="File has been removed from server.")

    return web.FileResponse(
        path=file_path,
        headers={
            "Content-Disposition": f'attachment; filename="{meta["original_name"]}"',
        }
    )

async def web_index(request: web.Request):
    """Simple status page."""
    db = load_db()
    total = len(db)
    html = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <title>Telegram File Link Bot</title>
  <style>
    body {{ font-family: monospace; background: #0d0d0d; color: #00ff99;
            display: flex; align-items: center; justify-content: center;
            height: 100vh; margin: 0; }}
    .box {{ text-align: center; border: 1px solid #00ff99; padding: 2rem 3rem; }}
    h1 {{ font-size: 2rem; margin-bottom: 0.5rem; }}
    p  {{ color: #aaa; }}
  </style>
</head>
<body>
  <div class="box">
    <h1>🤖 File Link Bot</h1>
    <p>Bot is running ✅</p>
    <p>Files served so far: <strong style="color:#fff">{total}</strong></p>
    <p style="margin-top:1.5rem;font-size:0.8rem;">Send any file to the bot on Telegram<br>to get a direct download link.</p>
  </div>
</body>
</html>"""
    return web.Response(text=html, content_type="text/html")

# ── Entrypoint ─────────────────────────────────────────────────────────────────
async def main():
    # Build Telegram app
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(
        filters.Document.ALL | filters.VIDEO | filters.AUDIO |
        filters.VOICE | filters.PHOTO,
        handle_file
    ))

    # Build web app
    webserver = web.Application()
    webserver.router.add_get("/",                    web_index)
    webserver.router.add_get("/download/{file_id}",  web_download)

    runner = web.AppRunner(webserver)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    log.info("Web server listening on port %d", PORT)

    # Start bot (polling)
    await app.initialize()
    await app.start()
    await app.updater.start_polling(drop_pending_updates=True)
    log.info("Telegram bot started")

    # Keep running forever
    try:
        await asyncio.Event().wait()
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()
        await runner.cleanup()

if __name__ == "__main__":
    asyncio.run(main())
