"""Extract one or more still frames from a replied-to video using system FFmpeg."""
import asyncio
import math
import re
import shutil
import time
from pathlib import Path

import psutil
from pyrogram import filters
from pyrogram.types import InputMediaPhoto, Message

from bot import app
from utils.job_queue import queue_job
from config import Config
from utils.cancel_state import (
    OperationCancelled, clear, get_phase, is_cancelled, set_phase, start_phase,
)
from utils.helpers import get_media_info
from utils.progress import fmt_bytes, progress_cb, make_bar

P = Config.CMD_PREFIX
TEMP = Path("temp")
TEMP.mkdir(exist_ok=True)

ALLOWED_COUNTS = {1, 5, 10, 15, 20}
VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi",
    ".mpeg", ".mpg", ".ts", ".3gp",
}
TIME_RE = re.compile(r"^(?:(\d+):)?([0-5]?\d):([0-5]?\d(?:\.\d+)?)$")


def _parse_timestamp(value: str):
    """Parse HH:MM:SS, MM:SS, or MM:SS.sss into seconds."""
    match = TIME_RE.fullmatch(value)
    if not match:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = float(match.group(3))
    if seconds >= 60:
        return None
    return hours * 3600 + minutes * 60 + seconds


async def _probe_duration(ffprobe: str, path: Path) -> float:
    proc = await asyncio.create_subprocess_exec(
        ffprobe, "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("FFprobe timed out while reading the video.")

    if proc.returncode != 0:
        raise RuntimeError("Could not read the video duration. The file may be damaged or unsupported.")

    try:
        duration = float(stdout.decode().strip())
    except (TypeError, ValueError):
        raise RuntimeError("The video duration could not be detected.")

    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError("The video has no valid duration.")
    return duration


def _frame_times(duration: float, count: int):
    # Keep frames away from the very first/last instant, where some videos
    # may contain black frames or incomplete transitions.
    return [duration * index / (count + 1) for index in range(1, count + 1)]


@app.on_message(filters.me & filters.command("screenshot", prefixes=P))
@queue_job("Screenshot")
async def cmd_screenshot(client, msg: Message):
    dest = msg.chat.id
    args = (msg.text or "").split()
    source = msg.reply_to_message

    count = 1
    custom_time = None
    if len(args) > 2:
        await msg.edit(
            f"Usage: reply to a video with `{P}screenshot [1|5|10|15|20]` "
            f"or `{P}screenshot HH:MM:SS`."
        )
        return
    if len(args) == 2:
        if args[1].isdigit():
            count = int(args[1])
            if count not in ALLOWED_COUNTS:
                await msg.edit("Choose 1, 5, 10, 15, or 20 screenshots.")
                return
        else:
            custom_time = _parse_timestamp(args[1])
            if custom_time is None:
                await msg.edit(
                    f"Invalid timestamp. Use `{P}screenshot 00:00:15` "
                    "or choose 5, 10, 15, or 20 screenshots."
                )
                return

    if not source:
        await msg.edit(f"Reply to a video with `{P}screenshot`.")
        return

    media = get_media_info(source)
    if not media:
        await msg.edit("The replied message does not contain a video.")
        return

    suffix = Path(media.get("name") or "").suffix.lower()
    mime = (media.get("mime") or "").lower()
    is_video = media.get("type") in ("video", "video_note", "animation")
    is_video_document = media.get("type") == "document" and (
        mime.startswith("video/") or suffix in VIDEO_EXTENSIONS
    )
    if not (is_video or is_video_document):
        await msg.edit("Please reply to a video or a video file.")
        return

    size = int(media.get("size") or 0)
    if size and size > Config.MAX_DL_BYTES:
        await msg.edit(
            f"Video exceeds the configured download limit ({fmt_bytes(Config.MAX_DL_BYTES)})."
        )
        return

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        await msg.edit("❌ FFmpeg and FFprobe are not installed on this hosting environment.")
        return

    user_id = client.me.id
    active_phase = get_phase(user_id)
    if active_phase:
        await msg.edit(f"Another operation is already {active_phase}. Finish or cancel it first.")
        return

    work_dir = TEMP / f"screenshot_{msg.id}"
    input_suffix = suffix if suffix in VIDEO_EXTENSIONS else ".mp4"
    input_path = work_dir / f"source{input_suffix}"
    work_dir.mkdir(parents=True, exist_ok=True)

    # The original video and generated JPEGs coexist until upload completes.
    free_disk = psutil.disk_usage(str(TEMP)).free
    required = (size + 20 * 1024 * 1024) if size else 50 * 1024 * 1024
    if free_disk < required:
        shutil.rmtree(work_dir, ignore_errors=True)
        await msg.edit("❌ Not enough free disk space to process this video safely.")
        return

    await msg.delete()
    status = await client.send_message(dest, "⬇️ Downloading video for screenshots...")
    process = None

    try:
        start_phase(user_id, "downloading")
        downloaded = await client.download_media(
            source,
            file_name=str(input_path),
            progress=progress_cb,
            progress_args=(status, time.time(), [0.0], "Download", "Video", user_id),
        )
        if not downloaded:
            raise RuntimeError("Telegram did not return a downloaded video.")
        input_path = Path(downloaded)
        if input_path.stat().st_size == 0:
            raise RuntimeError("The downloaded video is empty.")
        if is_cancelled(user_id):
            raise OperationCancelled()

        duration = await _probe_duration(ffprobe, input_path)
        if custom_time is not None:
            if custom_time >= duration:
                raise RuntimeError(
                    f"Timestamp is outside the video. Duration: {duration:.2f} seconds."
                )
            timestamps = [custom_time]
        else:
            timestamps = _frame_times(duration, count)

        set_phase(user_id, "extracting")
        await status.edit(
            f"🎞 Extracting {len(timestamps)} screenshot(s)...\n"
            "Frames are selected at evenly spaced points in the video.\n"
            "Send `.cancel` to stop."
        )

        images = []
        last_status_edit = 0.0
        for index, timestamp in enumerate(timestamps, 1):
            if is_cancelled(user_id):
                raise OperationCancelled()
            output_path = work_dir / f"frame_{index:02d}.jpg"
            process = await asyncio.create_subprocess_exec(
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{timestamp:.3f}", "-i", str(input_path),
                "-map", "0:v:0", "-frames:v", "1", "-q:v", "3",
                "-f", "image2", str(output_path),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, stderr = await asyncio.wait_for(process.communicate(), timeout=45)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
                raise RuntimeError(f"FFmpeg timed out extracting frame {index}.")
            if process.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
                detail = stderr.decode(errors="replace").strip()[-250:]
                raise RuntimeError(
                    f"Could not extract frame {index}."
                    + (f" {detail}" if detail else "")
                )
            images.append(output_path)
            now = time.monotonic()
            if now - last_status_edit >= 4 or index == len(timestamps):
                last_status_edit = now
                percent = index / len(timestamps) * 100
                await status.edit(
                    f"🎞 Extracting screenshots...\n{make_bar(percent)} **{percent:.1f}%**\n"
                    f"Frames: {index}/{len(timestamps)}"
                )

        if is_cancelled(user_id):
            raise OperationCancelled()

        set_phase(user_id, "uploading")
        await status.edit(f"⬆️ Uploading {len(images)} screenshot(s) to Telegram...")

        if len(images) == 1:
            await client.send_photo(
                dest, str(images[0]),
                caption=f"📸 Screenshot at {timestamps[0]:.2f}s",
            )
        else:
            # Telegram media groups accept at most 10 items each.
            for offset in range(0, len(images), 10):
                if is_cancelled(user_id):
                    raise OperationCancelled()
                batch = images[offset:offset + 10]
                batch_start = offset + 1
                batch_end = offset + len(batch)
                media_group = [
                    InputMediaPhoto(
                        str(path),
                        caption=(
                            f"📸 Screenshots {batch_start}–{batch_end} of {len(images)}"
                            if index == 0 else ""
                        ),
                    )
                    for index, path in enumerate(batch)
                ]
                await client.send_media_group(dest, media_group)

        await status.edit(f"✅ Done! Sent {len(images)} screenshot(s).")
        await asyncio.sleep(4)
        await status.delete()

    except OperationCancelled:
        if process and process.returncode is None:
            process.kill()
            await process.wait()
        try:
            await status.edit("🛑 Screenshot extraction cancelled.")
            await asyncio.sleep(3)
            await status.delete()
        except Exception:
            pass
    except Exception as exc:
        try:
            await status.edit(f"❌ Screenshot failed: `{str(exc)[:700]}`")
        except Exception:
            pass
    finally:
        clear(user_id)
        shutil.rmtree(work_dir, ignore_errors=True)
