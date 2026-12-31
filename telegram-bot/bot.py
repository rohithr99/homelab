"""
Jellyfin Telegram Bot
=====================
A real telegram bot (created via @BotFather) that only responds to users you
explicitily allow. Approved users send/forward a video and it gets saved to a
folder Jellyfin scans.
"""

import os
import shutil
import time
import asyncio
import logging
import requests
from telegram import Update
from telegram.ext import ApplicationBuilder, MessageHandler, ContextTypes, filters

BOT_TOKEN = os.environ["BOT_TOKEN"]
LOCAL_API_URL = os.environ.get("LOCAL_API_URL", "http://telegram-bot-api:8081")
DOWNLOAD_DIR = os.environ.get("DOWNLOAD_DIR", "/downloads")
FILE_UID = int(os.environ.get("FILE_UID", "1000"))
FILE_GID = int(os.environ.get("FILE_GID", "1000"))
JELLYFIN_URL = os.environ.get("JELLYFIN_URL", "")
JELLYFIN_API_KEY = os.environ.get("JELLYFIN_API_KEY", "")

ALLOWED_USER_IDS = {
        int(uid.strip())
        for uid in os.environ.get("ALLOWED_USER_IDS","").split(",")
        if uid.strip()
        }

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
log = logging.getLogger(__name__)

def notify_jellyfin_scan():
    """Ask Jellyfin to rescan its library so the new file shows up right away."""
    if not JELLYFIN_URL or not JELLYFIN_API_KEY:
        return  # Jellyfin auto-scan is not configured, skip
    try:
        requests.post(
                f"{JELLYFIN_URL}/Library/Refresh",
                headers={"X-Emby-Token": JELLYFIN_API_KEY},
                timeout=10,
                )
    except requests.RequestException as e:
        log.warning(f"Could not trigger Jellyfin scan: {e}")

# -----------------------------------------------------------------------
# Message Handler
# This function runs everytime ANY user sends the bot a video/document.
# -----------------------------------------------------------------------

async def handle_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.effective_message

    if user.id not in ALLOWED_USER_IDS:
        await message.reply_text("You're not authorized to use this bot.")
        log.warning(f"Blocked unauthorized user: {user.id} (@{user.username})")
        return

    file_obj = message.video or message.document
    if not file_obj:
        await message.reply_text("Send me a video file and I'll add it to Jellyfin.")
        return

    display_name = file_obj.file_name or "file"
    status_msg = await message.reply_text(f"Downloading '{display_name}'...")
    start = time.monotonic()

    download_task = asyncio.create_task(context.bot.get_file(file_obj.file_id))
    try:
        while not download_task.done():
            await asyncio.wait({download_task}, timeout=15)
            if not download_task.done():
                elapsed = int(time.monotonic() - start)
                try:
                    await status_msg.edit_text(f"Still downloading '{display_name}'..({elapsed})s")
                except Exception:
                    pass
        tg_file = download_task.result()
    except Exception as e:
        log.error(f"get_file failed: {e}")
        await status_msg.edit_text(f"Download failed: {e}")
        return
    
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    dest_name = file_obj.file_name or f"{file_obj.file_id}.mp4"
    dest_path = os.path.join(DOWNLOAD_DIR, dest_name)

    # In local mode, tg_file.file_path is a real path on the shared disk.
    # we just move it into our downloads folder.
    #(Fallback to a normal HTTP download if that path isn't reachable for some reason.)
    try:
        await status_msg.edit_text(f"Download finished. Moving '{display_name}'...")
        if os.path.exists(tg_file.file_path):
            await asyncio.to_thread(shutil.move, tg_file.file_path, dest_path)
        else:
            await tg_file.download_to_drive(dest_path)
    except Exception as e:
        log.error(f"Saving file failed: {e}")
        await status_msg.edit_text(f"Couldn't save the file: {e}")
        return

    # The bot runs as root, so the saved file belongs to root. Hand it to the
    # user Jellyfin and Radarr run as, and make it readable.
    try:
        os.chown(dest_path, FILE_UID, FILE_GID)
        os.chmod(dest_path, 0o664)
    except OSError as e:
        log.warning(f"Could not fix permissions on {dest_path}: {e}")

    await asyncio.to_thread(notify_jellyfin_scan)
    elapsed = int(time.monotonic() - start)
    await status_msg.edit_text(f"Done! Saved as '{dest_name}' in {elapsed}s.")
    log.info(f"saved {dest_path} (requested by {user.id})")

def main():
    # ApplicationBuilder configures and creates the bot instance
    app = (
            ApplicationBuilder()
            .token(BOT_TOKEN)
            .base_url(f"{LOCAL_API_URL}/bot")           #pointing to our telegram server
            .base_file_url(f"{LOCAL_API_URL}/file/bot") #same, for the file downloads
            .local_mode(True)                           #tells the library files live on the local disk
            .read_timeout(3600)
            .write_timeout(3600)
            .connect_timeout(60)
            .pool_timeout(3600)
            .concurrent_updates(True)
            .build()
            )
    #Register the handler: "whenever a message contains a video OR any document, call the handle_media"
    app.add_handler(MessageHandler(filters.VIDEO | filters.Document.ALL, handle_media))

    log.info("Bot starting...!")
    app.run_polling() # Keeps the process alive, continuously checking for new messages


if __name__ == "__main__":
    main()
