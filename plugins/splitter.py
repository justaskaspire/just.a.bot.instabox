"""Split a replied-to video into shorter, independently playable MP4 clips."""
import asyncio
import math
import re
import shutil
import time
from pathlib import Path

import psutil
from pyrogram import filters
from pyrogram.types import Message

from bot import app
from utils.job_queue import queue_job
from config import Config
from utils.cancel_state import (
    OperationCancelled,
    clear,
    is_cancelled,
    set_phase,
    start_phase,
)
from utils.helpers import get_media_info, safe_filename
from utils.progress import fmt_bytes, progress_cb


P = Config.CMD_PREFIX
TEMP = Path("temp")
TEMP.mkdir(exist_ok=True)

MIN_SPLIT_MINUTES = 1
MAX_SPLIT_MINUTES = 120
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".mpeg", ".mpg", ".ts"}


async def _probe_duration(ffprobe: str, path: Path) -> float:
    proc = await asyncio.create_subprocess_exec(
        ffprobe,
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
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


@app.on_message(filters.me & filters.command("split", prefixes=P))
@queue_job("Split")
async def cmd_split(client, msg: Message):
    dest = msg.chat.id
    args = (msg.text or "").split()
    source = msg.reply_to_message

    # Keep the command available as a compact usage/help response.
    if len(args) != 2 or not args[1].isdigit():
        await msg.delete()
        note = await client.send_message(
            dest,
            f"Reply to a video with `{P}split <minutes>`.\n"
            f"Examples: `{P}split 5`, `{P}split 10`, `{P}split 20`, `{P}split 30`.\n"
            f"Allowed duration: {MIN_SPLIT_MINUTES}–{MAX_SPLIT_MINUTES} minutes per clip."
        )
        await asyncio.sleep(10)
        await note.delete()
        return

    minutes = int(args[1])
    await msg.delete()

    if not MIN_SPLIT_MINUTES <= minutes <= MAX_SPLIT_MINUTES:
        await client.send_message(
            dest,
            f"Choose a clip duration between {MIN_SPLIT_MINUTES} and {MAX_SPLIT_MINUTES} minutes."
        )
        return

    if not source:
        await client.send_message(dest, f"Reply to a video with `{P}split {minutes}`.")
        return

    media = get_media_info(source)
    if not media:
        await client.send_message(dest, "The replied message does not contain a video.")
        return

    mime = (media.get("mime") or "").lower()
    suffix = Path(media.get("name") or "").suffix.lower()
    is_video = media.get("type") in ("video", "video_note", "animation")
    is_video_document = media.get("type") == "document" and (
        mime.startswith("video/") or suffix in VIDEO_EXTENSIONS
    )
    if not (is_video or is_video_document):
        await client.send_message(dest, "Please reply to a video or a video file.")
        return

    size = int(media.get("size") or 0)
    if size and size > Config.MAX_DL_BYTES:
        await client.send_message(
            dest,
            f"Video exceeds the configured download limit ({fmt_bytes(Config.MAX_DL_BYTES)})."
        )
        return

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        await client.send_message(
            dest,
            "❌ FFmpeg and FFprobe are required but were not found on this hosting environment."
        )
        return

    user_id = client.me.id
    work_dir = TEMP / f"split_{msg.id}"
    input_suffix = suffix if re.fullmatch(r"\.[a-zA-Z0-9]{1,8}", suffix or "") else ".bin"
    input_path = work_dir / f"source{input_suffix}"
    output_pattern = work_dir / "part_%03d.mp4"
    status = await client.send_message(dest, "⬇️ Downloading video for splitting...")
    process = None
    work_dir.mkdir(parents=True, exist_ok=True)

    try:
        # The source and generated clips coexist temporarily; require a conservative disk margin.
        free_disk = psutil.disk_usage(str(TEMP)).free
        required = max(200 * 1024 * 1024, int(size * 2.1)) if size else 200 * 1024 * 1024
        if size and free_disk < required:
            raise RuntimeError("Not enough free disk space to download and split this video safely.")

        start_phase(user_id, "downloading")
        t0 = time.time()
        last = [0.0]
        downloaded = await client.download_media(
            source,
            file_name=str(input_path),
            progress=progress_cb,
            progress_args=(status, t0, last, "Download", "Original video", user_id),
        )
        if not downloaded:
            raise RuntimeError("Telegram did not return a downloaded video.")
        input_path = Path(downloaded)

        if is_cancelled(user_id):
            raise OperationCancelled()

        duration = await _probe_duration(ffprobe, input_path)
        segment_seconds = minutes * 60
        expected_parts = math.ceil(duration / segment_seconds)

        # Stream copy avoids re-encoding, so the source video/audio quality is retained.
        # Segment boundaries are keyframe-aligned and can differ slightly from exact minute marks.
        set_phase(user_id, "splitting")
        await status.edit(
            "✂️ Splitting video...\n"
            f"Duration: {int(duration // 60)}m {int(duration % 60)}s\n"
            f"Clip length: {minutes} minutes\n"
            f"Expected clips: {expected_parts}\n"
            "Quality: stream copy (no re-encoding)\n"
            "Send `.cancel` to stop."
        )

        process = await asyncio.create_subprocess_exec(
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(input_path),
            "-map", "0:v:0",
            "-map", "0:a?",
            "-c", "copy",
            "-sn", "-dn",
            "-f", "segment",
            "-segment_time", str(segment_seconds),
            "-reset_timestamps", "1",
            "-segment_format", "mp4",
            "-segment_format_options", "movflags=+faststart",
            "-progress", "pipe:1",
            "-nostats",
            str(output_pattern),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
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
                if now - last_edit >= 6:
                    last_edit = now
                    elapsed_us = int(line.decode(errors="ignore").split("=", 1)[-1].strip() or 0)
                    processed = min(100, elapsed_us / max(duration * 1_000_000, 1) * 100)
                    await status.edit(
                        "✂️ Splitting video...\n"
                        f"Progress: {processed:.1f}%\n"
                        f"Clip length: {minutes} minutes\n"
                        "Quality: stream copy (no re-encoding)\n"
                        "Send `.cancel` to stop."
                    )

        return_code = await process.wait()
        if return_code != 0:
            raise RuntimeError(
                "FFmpeg could not split this video. Its codec or container may be incompatible "
                "with MP4 stream-copy splitting; no re-encoding was attempted."
            )

        parts = sorted(work_dir.glob("part_*.mp4"))
        if not parts:
            raise RuntimeError("FFmpeg finished but did not create any video clips.")

        set_phase(user_id, "uploading")
        await status.edit(f"⬆️ Uploading {len(parts)} clips to Telegram...")
        for index, part in enumerate(parts, 1):
            if is_cancelled(user_id):
                raise OperationCancelled()
            last_upload = [0.0]
            await status.edit(
                f"⬆️ Uploading clip {index}/{len(parts)}...\n"
                f"File size: {fmt_bytes(part.stat().st_size)}\n"
                "Send `.cancel` to stop."
            )
            await client.send_video(
                dest,
                str(part),
                caption=(
                    f"🎬 {safe_filename(Path(media.get('name') or 'video').stem)} "
                    f"— Part {index}/{len(parts)}\n"
                    f"Target clip length: {minutes} min"
                ),
                supports_streaming=True,
                progress=progress_cb,
                progress_args=(status, time.time(), last_upload, "Upload", f"Part {index}/{len(parts)}", user_id),
            )

        await status.edit(
            f"✅ Split complete! Uploaded {len(parts)} clips.\n"
            f"Original duration: {int(duration // 60)}m {int(duration % 60)}s\n"
            f"Target clip length: {minutes} minutes.\n"
            "Note: cut points follow video keyframes, so individual clips may be slightly longer or shorter."
        )
        await asyncio.sleep(8)
        await status.delete()

    except OperationCancelled:
        if process and process.returncode is None:
            process.terminate()
            await process.wait()
        try:
            await status.edit("🛑 Video splitting cancelled.")
            await asyncio.sleep(4)
            await status.delete()
        except Exception:
            pass
    except Exception as exc:
        try:
            await status.edit(f"❌ Split failed: `{str(exc)[:900]}`")
        except Exception:
            pass
    finally:
        clear(user_id)
        shutil.rmtree(work_dir, ignore_errors=True)
