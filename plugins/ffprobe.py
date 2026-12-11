"""Separate advanced video inspection and media-size commands."""
import asyncio
import json
import shutil
from pathlib import Path
from html import escape

from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from bot import app
from config import Config

P = Config.CMD_PREFIX
TEMP = Path("temp")
TEMP.mkdir(exist_ok=True)
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".mpeg", ".mpg", ".ts", ".3gp", ".m2ts", ".ogv"}


def _media(message):
    for attr in ("video", "video_note", "animation", "document"):
        obj = getattr(message, attr, None)
        if obj is not None:
            mime = (getattr(obj, "mime_type", None) or "").lower()
            name = getattr(obj, "file_name", None) or ""
            if attr != "document" or mime.startswith("video/") or Path(name).suffix.lower() in VIDEO_EXTENSIONS:
                return obj
    return None


def _file_size(obj):
    size = getattr(obj, "file_size", None)
    if size is None:
        return None
    return f"{size / (1024 ** 2):.2f} MB"


def _bitrate(value):
    try:
        rate = int(value)
    except (TypeError, ValueError):
        return None
    return f"{rate / 1_000_000:.2f} Mbps" if rate >= 1_000_000 else f"{rate / 1000:.1f} kbps"


def _rate(value):
    try:
        if not value or value == "0/0":
            return None
        if "/" in str(value):
            a, b = value.split("/", 1)
            result = float(a) / float(b)
        else:
            result = float(value)
        return f"{result:.3f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError, ZeroDivisionError):
        return None


@app.on_message(filters.me & filters.command("size", prefixes=P))
async def cmd_size(client, msg: Message):
    target = msg.reply_to_message
    if not target:
        await msg.edit(f"Reply to a media message with <code>{escape(P)}size</code>.", parse_mode=ParseMode.HTML)
        return
    obj = _media(target)
    if obj is None:
        # Include non-video media types too; this command reports the file size only.
        for attr in ("photo", "audio", "voice", "sticker"):
            obj = getattr(target, attr, None)
            if obj is not None:
                break
    if obj is None or getattr(obj, "file_size", None) is None:
        await msg.edit("File size unavailable for this message.")
        return
    await msg.edit(_file_size(obj) or "File size unavailable.")


@app.on_message(filters.me & filters.command("ffprobe", prefixes=P))
async def cmd_ffprobe(client, msg: Message):
    target = msg.reply_to_message
    if not target:
        await msg.edit(f"Reply to a video with <code>{escape(P)}ffprobe</code>.", parse_mode=ParseMode.HTML)
        return
    obj = _media(target)
    if obj is None:
        await msg.edit("Please reply to a video file.")
        return
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        await msg.edit("❌ FFprobe is not installed on this host.")
        return

    expected = int(getattr(obj, "file_size", 0) or 0)
    limit = int(getattr(Config, "MAX_DL_BYTES", 0) or 0)
    if limit and expected > limit:
        await msg.edit(f"❌ Video exceeds the configured download limit ({limit / 1024 ** 2:.2f} MB).")
        return
    free = shutil.disk_usage(str(TEMP)).free
    if expected and free < expected + 30 * 1024 ** 2:
        await msg.edit(f"❌ Not enough free temporary storage. Video size: {expected / 1024 ** 2:.2f} MB")
        return

    work = TEMP / f"ffprobe_{msg.id}"
    work.mkdir(parents=True, exist_ok=True)
    status = await msg.edit("⏳ Downloading video temporarily for FFprobe…")
    try:
        filename = getattr(obj, "file_name", None) or f"video_{target.id}.mp4"
        suffix = Path(filename).suffix.lower()
        if suffix not in VIDEO_EXTENSIONS:
            suffix = ".mp4"
        downloaded = await client.download_media(target, file_name=str(work / f"source{suffix}"))
        if not downloaded:
            raise RuntimeError("Telegram did not return a downloaded file.")
        path = Path(downloaded)
        if not path.exists() or path.stat().st_size == 0:
            raise RuntimeError("Downloaded file is empty.")

        proc = await asyncio.create_subprocess_exec(
            ffprobe, "-v", "error", "-show_entries",
            "format=format_name,duration,size,bit_rate:stream=index,codec_type,codec_name,profile,width,height,avg_frame_rate,r_frame_rate,bit_rate,pix_fmt,display_aspect_ratio,sample_rate,channels,channel_layout",
            "-of", "json", str(path),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=45)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise RuntimeError("FFprobe timed out after 45 seconds.")
        if proc.returncode:
            raise RuntimeError(stderr.decode(errors="replace").strip()[:200] or "FFprobe failed.")
        data = json.loads(stdout.decode("utf-8", errors="replace"))
        fmt = data.get("format") or {}
        streams = data.get("streams") or []
        video = next((s for s in streams if s.get("codec_type") == "video"), None)
        audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
        if not video:
            raise RuntimeError("No video stream was detected.")

        lines = ["<b>🎞 ADVANCED VIDEO INSPECTION (FFPROBE)</b>"]
        if fmt.get("format_name"):
            lines.append(f"Container: {escape(str(fmt['format_name']))}")
        try:
            seconds = float(fmt["duration"])
            mins, secs = divmod(int(seconds), 60)
            hours, mins = divmod(mins, 60)
            stamp = f"{hours:02d}:{mins:02d}:{secs:02d}" if hours else f"{mins:02d}:{secs:02d}"
            lines.append(f"Duration: {stamp} ({seconds:.3f}s)")
        except (KeyError, TypeError, ValueError):
            pass
        for key, label in (("codec_name", "Video codec"), ("profile", "Profile"), ("width", "Width"), ("height", "Height"), ("pix_fmt", "Pixel format"), ("display_aspect_ratio", "Aspect ratio")):
            if video.get(key) not in (None, ""):
                lines.append(f"{label}: {escape(str(video[key]))}")
        fps = _rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate"))
        if fps:
            lines.append(f"Frame rate: {fps} FPS")
        if video.get("bit_rate"):
            lines.append(f"Video bitrate: {_bitrate(video['bit_rate'])}")
        if audio:
            parts = [str(audio[k]) for k in ("codec_name", "sample_rate", "channels", "channel_layout") if audio.get(k)]
            lines.append("Audio: " + escape(" · ".join(parts)) if parts else "Audio: Present")
            if audio.get("bit_rate"):
                lines.append(f"Audio bitrate: {_bitrate(audio['bit_rate'])}")
        else:
            lines.append("Audio: No audio stream")
        if fmt.get("bit_rate"):
            lines.append(f"Overall bitrate: {_bitrate(fmt['bit_rate'])}")
        if fmt.get("size"):
            lines.append(f"File size: {int(fmt['size']) / 1024 ** 2:.2f} MB")
        lines.append("<i>Temporary download is removed after inspection.</i>")
        await status.edit("\n".join(lines), parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    except Exception as exc:
        await status.edit(f"❌ FFprobe inspection failed: {escape(str(exc)[:220])}", parse_mode=ParseMode.HTML)
    finally:
        shutil.rmtree(work, ignore_errors=True)
