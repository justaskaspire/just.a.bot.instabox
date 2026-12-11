"""Experimental streaming video compression; keeps the original .compress untouched."""
import asyncio
import shutil
import time
from pathlib import Path

import psutil
from pyrogram import filters
from pyrogram.types import Message

from bot import app
from config import Config
from utils.cancel_state import (
    OperationCancelled, clear, is_cancelled, set_phase, start_phase,
)
from utils.helpers import get_media_info
from utils.job_queue import queue_job
from utils.progress import fmt_bytes, fmt_eta, make_bar, progress_cb, safe_edit

P = Config.CMD_PREFIX
TEMP = Path("temp")
TEMP.mkdir(exist_ok=True)
DISK_RESERVE = 64 * 1024 * 1024
# Stop the job before container-wide memory reaches the OOM boundary.
# This is a soft safety guard, not an OS-enforced per-process memory cap.
MEMORY_WARN_RATIO = 0.70
MEMORY_CRITICAL_RATIO = 0.85
MEMORY_POLL_INTERVAL = 0.5


def _container_memory():
    """Return (current_bytes, limit_bytes) from cgroup v2 or v1, if available."""
    candidates = (
        ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory.max"),
        ("/sys/fs/cgroup/memory/memory.usage_in_bytes",
         "/sys/fs/cgroup/memory/memory.limit_in_bytes"),
        ("/sys/fs/cgroup/memory.usage_in_bytes",
         "/sys/fs/cgroup/memory.limit_in_bytes"),
    )
    for current_path, limit_path in candidates:
        try:
            current = Path(current_path).read_text(encoding="ascii").strip()
            limit = Path(limit_path).read_text(encoding="ascii").strip()
            if not current or not limit or limit == "max":
                continue
            used, total = int(current), int(limit)
            if 0 < total < (1 << 60):
                return used, total
        except (OSError, ValueError):
            continue
    return None


def _duration_from_message(source, media_type):
    """Return known Telegram duration, or None when Telegram does not expose it."""
    for name in (media_type,):
        obj = getattr(source, name, None)
        value = getattr(obj, "duration", None) if obj else None
        if value:
            try:
                value = float(value)
                if value > 0:
                    return value
            except (TypeError, ValueError):
                pass
    return None


def _status(progress, elapsed, output_size, duration, memory_warning=False):
    if duration:
        eta = elapsed * (100 - progress) / progress if progress > 0 else 0
        progress_line = f"{make_bar(progress)} **{progress:.1f}%**"
        eta_line = f"⏳ Estimated time left: ~{fmt_eta(eta)}"
    else:
        progress_line = "Progress: processing stream (duration unavailable)"
        eta_line = "⏳ Remaining time: unavailable"
    return (
        "⚙️ **Streaming compression — experimental**\n"
        f"{progress_line}\n\n"
        f"📦 Output so far: {fmt_bytes(output_size)}\n"
        f"⏱️ Elapsed: {fmt_eta(elapsed)}\n"
        f"{eta_line}\n\n"
        "🎬 Resolution: 640×360\n"
        "🎞 FPS: 23\n"
        "🎚 Quality: CRF 26\n"
        "🔊 Audio: AAC 60 kbps\n\n"
        + ("\n\n⚠️ **High RAM usage detected.** The low-resource FFmpeg profile is active; monitoring continues." if memory_warning else "")
        + f"\n\nSend `{P}cancel` to stop."
    )


async def _stop_process(process):
    if process and process.returncode is None:
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()


@app.on_message(filters.me & filters.command("cpss", prefixes=P))
@queue_job("Streaming Compress")
async def cmd_compress_stream(client, msg: Message):
    source = msg.reply_to_message
    dest = msg.chat.id
    await msg.delete()

    if not source:
        await client.send_message(dest, f"Reply to a video with `{P}cpss`.")
        return

    media = get_media_info(source)
    if not media or media.get("type") not in ("video", "video_note", "animation", "document"):
        await client.send_message(dest, "Please reply to a video file.")
        return
    if media.get("type") == "document" and not (media.get("mime") or "").startswith("video/"):
        await client.send_message(dest, "The replied file is not a recognized video.")
        return

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        await client.send_message(dest, "❌ FFmpeg was not found on this hosting environment.")
        return

    if not _container_memory():
        await client.send_message(
            dest,
            "❌ .cpss cannot start safely because the container RAM limit is not exposed. "
            "Without a real RAM reading, the bot cannot enforce its memory safety thresholds.",
        )
        return

    size = int(media.get("size") or 0)
    if size and size > Config.MAX_DL_BYTES:
        await client.send_message(
            dest,
            f"❌ Video exceeds the configured download limit ({fmt_bytes(Config.MAX_DL_BYTES)}).",
        )
        return

    free_disk = psutil.disk_usage(str(TEMP)).free
    if free_disk <= DISK_RESERVE:
        await client.send_message(
            dest,
            "❌ Not enough free storage to safely create the compressed output. "
            f"At least {fmt_bytes(DISK_RESERVE)} must remain free.",
        )
        return

    user_id = client.me.id
    work_dir = TEMP / f"cpss_{msg.id}"
    output_path = work_dir / "compressed.mp4"
    work_dir.mkdir(parents=True, exist_ok=True)
    duration = _duration_from_message(source, media.get("type"))
    status = await client.send_message(dest, "🔄 Starting streaming compression...")
    process = None
    feeder = None

    try:
        start_phase(user_id, "streaming input")
        video_filter = (
            "scale=640:360:force_original_aspect_ratio=decrease,"
            "pad=640:360:(ow-iw)/2:(oh-ih)/2,fps=23"
        )
        args = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-filter_threads", "1", "-filter_complex_threads", "1", "-threads", "1",
            "-i", "pipe:0",
            "-map", "0:v:0", "-vf", video_filter,
            "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast",
            "-tune", "zerolatency", "-bf", "0", "-refs", "1",
            "-crf", "26", "-pix_fmt", "yuv420p",
            "-map", "0:a:0?", "-c:a", "aac", "-b:a", "60k",
            "-f", "mp4", "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats", str(output_path),
        ]
        process = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )

        async def feed_input():
            try:
                async for chunk in client.stream_media(source):
                    if is_cancelled(user_id):
                        raise OperationCancelled()
                    if not chunk:
                        continue
                    try:
                        process.stdin.write(chunk)
                        await process.stdin.drain()
                    except (BrokenPipeError, ConnectionResetError) as exc:
                        raise RuntimeError(
                            "FFmpeg stopped accepting the input stream. "
                            "This video may not be compatible with non-seekable streaming; "
                            "try the regular .compress command."
                        ) from exc
            finally:
                if process.stdin and not process.stdin.is_closing():
                    process.stdin.close()
                    try:
                        await process.stdin.wait_closed()
                    except (BrokenPipeError, ConnectionResetError):
                        pass

        feeder = asyncio.create_task(feed_input(), name=f"cpss-input-{msg.id}")
        started = time.monotonic()
        last_edit = 0.0
        last_progress = 0.0
        last_memory_check = 0.0
        memory_warning = False

        while True:
            if is_cancelled(user_id):
                raise OperationCancelled()
            now_check = time.monotonic()
            if now_check - last_memory_check >= MEMORY_POLL_INTERVAL:
                last_memory_check = now_check
                memory = _container_memory()
                if memory:
                    ram_used, ram_limit = memory
                    warning_at = int(ram_limit * MEMORY_WARN_RATIO)
                    critical_at = int(ram_limit * MEMORY_CRITICAL_RATIO)
                    if ram_used >= critical_at:
                        raise RuntimeError(
                            "Stopped at the critical RAM safety threshold: "
                            f"container RAM reached {fmt_bytes(ram_used)} of "
                            f"{fmt_bytes(ram_limit)} (85%). "
                            "FFmpeg was terminated and the incomplete output will be deleted."
                        )
                    if ram_used >= warning_at and not memory_warning:
                        memory_warning = True
                        print(
                            f"[CPSS] RAM warning: {ram_used}/{ram_limit} bytes; "
                            "continuing with the low-resource FFmpeg profile.",
                            flush=True,
                        )
                        await safe_edit(
                            status,
                            _status(last_progress, time.monotonic() - started,
                                    output_path.stat().st_size if output_path.exists() else 0,
                                    duration, memory_warning=True),
                        )
                else:
                    raise RuntimeError(
                        "Container RAM monitoring became unavailable during compression. "
                        "Stopped safely because the memory limit can no longer be verified."
                    )

            free_now = psutil.disk_usage(str(TEMP)).free
            if free_now <= DISK_RESERVE:
                raise RuntimeError(
                    "Stopped because free storage reached the 64 MB safety reserve. "
                    "The incomplete output will be deleted."
                )

            try:
                line = await asyncio.wait_for(process.stdout.readline(), timeout=MEMORY_POLL_INTERVAL)
            except asyncio.TimeoutError:
                if feeder.done() and feeder.exception():
                    raise feeder.exception()
                continue

            if not line:
                break

            if line.startswith(b"out_time_ms="):
                try:
                    elapsed_media = int(line.decode(errors="ignore").split("=", 1)[1].strip() or 0) / 1_000_000
                except (ValueError, IndexError):
                    elapsed_media = 0.0
                if duration:
                    last_progress = min(99.9, max(0.0, elapsed_media / duration * 100))
                now = time.monotonic()
                if now - last_edit >= 3:
                    last_edit = now
                    output_size = output_path.stat().st_size if output_path.exists() else 0
                    await safe_edit(
                        status,
                        _status(last_progress, now - started, output_size, duration, memory_warning),
                    )

        await feeder
        return_code = await process.wait()
        if return_code != 0:
            raise RuntimeError(
                "FFmpeg could not read or encode this streamed video. "
                "Some MP4 files require seeking to metadata near the end and cannot be decoded "
                "from a non-seekable stream. Try the regular .compress command instead."
            )
        if not output_path.exists() or output_path.stat().st_size == 0:
            raise RuntimeError("FFmpeg finished without creating a valid compressed video.")
        if is_cancelled(user_id):
            raise OperationCancelled()

        output_size = output_path.stat().st_size
        set_phase(user_id, "uploading")
        await safe_edit(
            status,
            "⬆️ Uploading compressed video...\n"
            f"Output size: {fmt_bytes(output_size)}\n"
            f"Original Telegram size: {fmt_bytes(size) if size else 'unknown'}",
        )
        await client.send_video(
            dest,
            str(output_path),
            caption=(
                "✅ **Streaming compression complete**\n"
                f"Original: {fmt_bytes(size) if size else 'unknown'}\n"
                f"Compressed: {fmt_bytes(output_size)}\n"
                "Settings: 640×360 · 23 FPS · H.264 CRF 26 · AAC 60 kbps"
            ),
            supports_streaming=True,
            progress=progress_cb,
            progress_args=(status, time.time(), [0.0], "Upload", "Compressed video", user_id),
        )
        await status.delete()

    except OperationCancelled:
        await _stop_process(process)
        if feeder and not feeder.done():
            feeder.cancel()
            await asyncio.gather(feeder, return_exceptions=True)
        await safe_edit(status, "🛑 Streaming compression cancelled.")
        await asyncio.sleep(3)
        await status.delete()
    except Exception as exc:
        await _stop_process(process)
        if feeder and not feeder.done():
            feeder.cancel()
            await asyncio.gather(feeder, return_exceptions=True)
        await safe_edit(status, f"❌ Streaming compression failed: `{str(exc)[:350]}`")
    finally:
        clear(user_id)
        shutil.rmtree(work_dir, ignore_errors=True)
