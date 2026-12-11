from pyrogram import filters
import os
from pyrogram.types import Message
from config import Config
from bot import app
from plugins.chat import *
from plugins.copy_ch import *
from plugins.core import *
from plugins.downloader import *
from plugins.Forward import *
from plugins.tools import *
from plugins.compressor import *
from plugins.compressor_stream import *
from plugins.audio_extractor import *
from plugins.splitter import *
from plugins.screenshot import *
from plugins.cut import *
from plugins.translate import *
from plugins.message_info import *
from plugins.ffprobe import *
from plugins.social_downloader import *
from plugins.ai import *
from plugins.ai_manager_controls import *
from utils.job_queue import *

P = Config.CMD_PREFIX
VERSION = "v0.5.0-beta.1"

HELP_TEXT = """
🤖 JUSTABOT · {version}

🔵 <code>{p}dl</code> — Download videos, photos and other supported media from YouTube, Instagram and TikTok.
🔵 <code>{p}get</code> — Download media from a Telegram message or a linked Telegram message.
🔵 <code>{p}batch</code> — Download a range of Telegram messages.
🔵 <code>{p}ren</code> — Forward messages from a linked Telegram message ID.
🔵 <code>{p}renfull</code> — Forward messages with original source attribution.

🟣 <code>{p}info</code> — Display user information or basic details about replied-to media.
🟣 <code>{p}size</code> — Display the file size in MB.
🟣 <code>{p}ffprobe</code> — Show advanced video and audio technical information.

🟠 <code>{p}compress</code> — Standard video compression with download + encoding progress.
🟠 <code>{p}cpss</code> — Experimental streaming compression; avoids saving the original locally. Some MP4 files may not be stream-compatible.
🟠 <code>{p}queue</code> / <code>{p}jobs</code> — View the running job, waiting jobs and recent results.
🟠 <code>{p}pausequeue</code> — Finish the current job, then pause the queue.
🟠 <code>{p}startjobs</code> — Start or resume paused queued jobs. (Alias: <code>{p}resumequeue</code>)
🟠 <code>{p}clearqueue</code> — Remove all waiting jobs (does not stop the running job).
🟠 <code>{p}canceljob ID</code> — Cancel one waiting job, e.g. <code>{p}canceljob 2</code>.
🟠 <code>{p}cut</code> — Extract a video section using start and end times.
🟠 <code>{p}split</code> — Split a video into clips of a specified duration.
🟠 <code>{p}screenshot</code> — Capture frames from a video at intervals or specific timestamps.
🟠 <code>{p}extractaudio</code> — Extract audio from videos in MP3, M4A, WAV, AAC or FLAC.

🟢 <code>{p}clear_storage</code> — Delete temporary files to free up storage.

🟣 <code>{p}ai</code> — Multi-provider AI chat with automatic fallback, media analysis, web search, URL inspection, and built-in knowledge of JustaBot commands. AI explains commands but never executes them. Use <code>{p}ai reset</code> to clear chat memory and <code>{p}ai status</code> to inspect providers.
🟣 <code>{p}translate</code> — Translate replied messages into your chosen language.
🟣 <code>{p}tts</code> — Convert text into speech.

⚪ <code>{p}ping</code> — Check Telegram latency.
⚪ <code>{p}status</code> — Display a one-time bot and system status report.
⚪ <code>{p}id</code> — Retrieve Telegram user, chat and message IDs.
⚪ <code>{p}del</code> — Delete replied-to messages or message ranges.
⚪ <code>{p}cancel</code> — Cancel only the running job and pause the remaining queue.
""".strip()


@app.on_message(filters.me & filters.command("help", prefixes=P))
async def cmd_help(_, msg: Message):
    print(f"[DIAG] help handler executed; message_id={msg.id}; prefix={P!r}", flush=True)
    await msg.edit(HELP_TEXT.format(p=P, version=VERSION))
