"""Cut a selected section from a replied-to video using fast FFmpeg stream copy."""
import asyncio
import math
import re
import shutil
import time
from pathlib import Path

from pyrogram import filters
from pyrogram.types import Message

from bot import app
from utils.job_queue import queue_job
from config import Config
from utils.cancel_state import (
    OperationCancelled, clear, get_phase, is_cancelled, set_phase, start_phase,
)
from utils.helpers import get_media_info, safe_filename
from utils.progress import fmt_bytes, progress_cb

P = Config.CMD_PREFIX
TEMP = Path("temp")
TEMP.mkdir(exist_ok=True)

VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi",
    ".mpeg", ".mpg", ".ts", ".3gp",
}
TIME_RE = re.compile(r"^(?:(\d+):)?([0-5]?\d):([0-5]?\d(?:\.\d+)?)$")


def _parse_time(value: str):
    """Accept seconds, MM:SS, or HH:MM:SS."""
    try:
        if value.isdigit() or re.fullmatch(r"\d+\.\d+", value):
            seconds = float(value)
        else:
            match = TIME_RE.fullmatch(value)
            if not match:
                return None
            hours = int(match.group(1) or 0)
            minutes = int(match.group(2))
            secs = float(match.group(3))
            if secs >= 60:
                return None
            seconds = hours * 3600 + minutes * 60 + secs
        return seconds if math.isfinite(seconds) and seconds >= 0 else None
    except (TypeError, ValueError):
        return None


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
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=45)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("FFprobe timed out while reading the video duration.")

    if proc.returncode != 0:
        raise RuntimeError("Could not read the video duration. The file may be damaged or unsupported.")
    try:
        duration = float(stdout.decode().strip())
    except (TypeError, ValueError):
        raise RuntimeError("The video duration could not be detected.")
    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError("The video has no valid duration.")
    return duration


def _time_label(seconds: float) -> str:
    whole = int(seconds)
    hours, rem = divmod(whole, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


@app.on_message(filters.me & filters.command("cut", prefixes=P))
@queue_job("Cut")
async def cmd_cut(client, msg: Message):
    dest = msg.chat.id
    args = (msg.text or "").split()
    source = msg.reply_to_message

    if len(args) != 3:
        await msg.edit(
            f"✂️ Reply to a video with {P}cut <start> <end>\n\n"
            f"Examples:\n"
            f"{P}cut 10 45 — from 10 to 45 seconds\n"
            f"{P}cut 01:20 02:30 — from 1:20 to 2:30\n"
            f"{P}cut 00:01:20 00:02:30 — HH:MM:SS timestamps\n\n"
            "Fast mode: stream copy (no re-encoding); cut points may shift to nearby keyframes."
        )
        return

    start = _parse_time(args[1])
    end = _parse_time(args[2])
    if start is None or end is None or end <= start:
        await msg.edit(
            f"❌ Invalid time range. Use seconds, MM:SS, or HH:MM:SS "
            f"and make sure end is after start. Example: {P}cut 10 45."
        )
        return

    if not source:
        await msg.edit(f"Reply to a video with {P}cut {args[1]} {args[2]}.")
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
            f"❌ Video exceeds the configured download limit ({fmt_bytes(Config.MAX_DL_BYTES)})."
        )
        return

    user_id = client.me.id
    active_phase = get_phase(user_id)
    if active_phase:
        await msg.edit(f"Another operation is already {active_phase}. Finish or cancel it first.")
        return

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        await msg.edit("❌ FFmpeg and FFprobe are required but were not found on this hosting environment.")
        return

    work_dir = TEMP / f"cut_{msg.id}"
    input_suffix = suffix if suffix in VIDEO_EXTENSIONS else ".mp4"
    input_path = work_dir / f"source{input_suffix}"
    output_path = work_dir / "cut.mp4"
    work_dir.mkdir(parents=True, exist_ok=True)

    free_disk = shutil.disk_usage(str(TEMP)).free
    required = size + 20 * 1024 * 1024 if size else 50 * 1024 * 1024
    if free_disk < required:
        shutil.rmtree(work_dir, ignore_errors=True)
        await msg.edit("❌ Not enough free disk space to download and cut this video safely.")
        return

    await msg.delete()
    status = await client.send_message(dest, "⬇️ Downloading video for cutting...")
    process = None

    try:
        start_phase(user_id, "downloading")
        downloaded = await client.download_media(
            source,
            file_name=str(input_path),
            progress=progress_cb,
            progress_args=(status, time.time(), [0.0], "Download", "Original video", user_id),
        )
        if not downloaded:
            raise RuntimeError("Telegram did not return a downloaded video.")
        input_path = Path(downloaded)
        if input_path.stat().st_size == 0:
            raise RuntimeError("Downloaded video is empty.")
        if is_cancelled(user_id):
            raise OperationCancelled()

        duration = await _probe_duration(ffprobe, input_path)
        if start >= duration or end > duration:
            raise RuntimeError(
                f"Requested range is outside the video. Video duration: {_time_label(duration)}."
            )

        clip_duration = end - start
        set_phase(user_id, "cutting")
        await status.edit(
            "✂️ Cutting video...\n"
            f"Range: {_time_label(start)} → {_time_label(end)}\n"
            f"Clip duration: {clip_duration:.1f}s\n"
            "Mode: fast stream copy (no re-encoding)\n"
            "Keyframe-based cuts may start/end slightly away from the exact timestamps.\n"
            f"Send {P}cancel to stop."
        )

        process = await asyncio.create_subprocess_exec(
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{start:.3f}", "-i", str(input_path),
            "-t", f"{clip_duration:.3f}",
            "-map", "0:v:0", "-map", "0:a?",
            "-c", "copy", "-avoid_negative_ts", "make_zero",
            "-sn", "-dn", "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats",
            str(output_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        last_edit = 0.0
        while True:
            line = await process.stdout.readline()
            if not line:
                break
            if is_cancelled(user_id):
                process.terminate()
                await process.wait()
                raise OperationCancelled()
            if line.startswith(b"out_time_ms="):
                now = time.time()
                if now - last_edit >= 3:
                    last_edit = now
                    try:
                        elapsed_us = int(line.decode(errors="ignore").split("=", 1)[-1].strip() or 0)
                    except ValueError:
                        elapsed_us = 0
                    percent = min(99.0, max(0.0, elapsed_us / max(clip_duration * 1_000_000, 1) * 100))
                    await status.edit(
                        "✂️ Cutting video...\n"
                        f"Progress: {percent:.1f}%\n"
                        f"Range: {_time_label(start)} → {_time_label(end)}\n"
                        "Mode: stream copy (no re-encoding)"
                    )

        _, stderr = await process.communicate()
        if process.returncode != 0 or not output_path.exists() or output_path.stat().st_size == 0:
            detail = stderr.decode(errors="replace").strip()[-350:]
            raise RuntimeError(
                "FFmpeg could not create the MP4 clip using stream copy. "
                "The source codec/container may not be compatible."
                + (f" Details: {detail}" if detail else "")
            )

        if is_cancelled(user_id):
            raise OperationCancelled()

        output_size = output_path.stat().st_size
        set_phase(user_id, "uploading")
        await status.edit(
            "⬆️ Uploading cut video...\n"
            f"Clip size: {fmt_bytes(output_size)}\n"
            f"Range: {_time_label(start)} → {_time_label(end)}"
        )
        original_name = safe_filename(Path(media.get("name") or "video").stem)
        await client.send_video(
            dest,
            str(output_path),
            file_name=f"{original_name}_cut.mp4",
            caption=(
                "✅ **Video cut complete**\n"
                f"Range: { _time_label(start) } – { _time_label(end) }\n"
                f"Clip length: {clip_duration:.1f}s\n"
                f"Size: {fmt_bytes(output_size)}\n"
                "Mode: stream copy (no re-encoding)"
            ),
            supports_streaming=True,
            progress=progress_cb,
            progress_args=(status, time.time(), [0.0], "Upload", "Cut video", user_id),
        )
        await status.delete()

    except OperationCancelled:
        if process and process.returncode is None:
            process.terminate()
            await process.wait()
        try:
            await status.edit("🛑 Video cutting cancelled.")
            await asyncio.sleep(3)
            await status.delete()
        except Exception:
            pass
    except Exception as exc:
        try:
            await status.edit(f"❌ Cut failed: {str(exc)[:700]}")
        except Exception:
            pass
    finally:
        clear(user_id)
        shutil.rmtree(work_dir, ignore_errors=True)
