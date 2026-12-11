from pathlib import Path
import shutil

from pyrogram import Client
from config import Config

# Remove temporary files left behind if the process was stopped unexpectedly.
# Normal operations also clean their own work directories in finally blocks.
TEMP_DIR = Path("temp")
TEMP_DIR.mkdir(parents=True, exist_ok=True)

for item in TEMP_DIR.iterdir():
    try:
        if item.is_symlink() or item.is_file():
            item.unlink()
        elif item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
    except OSError:
        # A stale file that cannot be removed should not prevent the bot starting.
        pass

app = Client(
    name="userbot",
    api_id=Config.API_ID,
    api_hash=Config.API_HASH,
    session_string=Config.SESSION_STRING,
    in_memory=True,      # no .session file on disk
    sleep_threshold=60
)
