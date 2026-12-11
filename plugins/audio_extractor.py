"""Extract audio tracks from replied videos in several formats."""
import asyncio
import json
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
    OperationCancelled, clear, is_cancelled, set_phase, start_phase,
)
from utils.helpers import get_media_info
from utils.progress import fmt_bytes, fmt_eta, progress_cb, make_bar, safe_edit

P = Config.CMD_PREFIX
TEMP = Path("temp")
TEMP.mkdir(exist_ok=True)

FORMATS = ("mp3", "m4a", "wav", "aac", "flac")


async def _probe_audio(ffprobe: str, path: Path) -> dict:
    proc = await asyncio.create_subprocess_exec(
        ffprobe, "-v", "error",
        "-show_entries", "format=duration:stream=codec_type,bit_rate,sample_rate,channels",
        "-of", "json", str(path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("FFprobe timed out while checking the video.")
    if proc.returncode != 0:
        raise RuntimeError(stderr.decode(errors="replace")[-250:] or "FFprobe could not read the video.")
    try:
        data = json.loads(stdout.decode(errors="replace"))
        duration = float(data.get("format", {}).get("duration") or 0)
    except (ValueError, TypeError, json.JSONDecodeError):
        raise RuntimeError("Could not read the video's duration.")
    streams = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    if not streams:
        raise RuntimeError("This video does not contain an audio track.")
    if duration <= 0:
        raise RuntimeError("The video has no valid duration.")
    stream = streams[0]
    return {
        "duration": duration,
        "bitrate": int(stream.get("bit_rate") or 0),
        "sample_rate": int(stream.get("sample_rate") or 44100),
        "channels": int(stream.get("channels") or 2),
    }


def _audio_command(ffmpeg: str, source: Path, output: Path, fmt: str):
    args = [ffmpeg, "-y", "-i", str(source), "-map", "0:a:0", "-vn", "-sn", "-dn"]
    if fmt == "mp3":
        args += ["-c:a", "libmp3lame", "-b:a", "128k"]
    elif fmt == "m4a":
        args += ["-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart"]
    elif fmt == "aac":
        args += ["-c:a", "aac", "-b:a", "128k", "-f", "adts"]
    elif fmt == "wav":
        args += ["-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2"]
    elif fmt == "flac":
        args += ["-c:a", "flac", "-compression_level", "5"]
    return args + ["-progress", "pipe:1", "-nostats", str(output)]


def _target_bytes(fmt: str, info: dict) -> int:
    duration = info["duration"]
    if fmt in ("mp3", "m4a", "aac"):
        bitrate = 128_000
    elif fmt == "wav":
        bitrate = 44_100 * 2 * 16 * 2
    else:
        # FLAC size varies with source material; this is only a rough display estimate.
        bitrate = info["bitrate"] or 900_000
        bitrate = min(max(bitrate, 350_000), 1_200_000)
    return max(1, int(bitrate * duration / 8 * 1.03))


def _status(progress, elapsed, current, target, fmt):
    left = max(0, target - current)
    eta = elapsed * (100 - progress) / progress if progress > 0 else 0
    return (
        f"🎵 **Extracting audio — {fmt.upper()}**\n"
        f"{make_bar(progress)} **{progress:.1f}%**\n\n"
        f"📦 Output: {fmt_bytes(current)} / ~{fmt_bytes(target)}\n"
        f"⏳ Remaining size: ~{fmt_bytes(left)}\n\n"
        f"⏱️ Elapsed: {fmt_eta(elapsed)}\n"
        f"⏳ Estimated time left: ~{fmt_eta(eta)}\n\n"
        "Send `.cancel` to stop."
    )


@app.on_message(filters.me & filters.command("extractaudio", prefixes=P))
@queue_job("Extract audio")
async def cmd_extract_audio(client, msg: Message):
    args = (msg.text or "").split()
    fmt = args[1].lower().lstrip(".") if len(args) > 1 else "mp3"
    source = msg.reply_to_message
    dest = msg.chat.id
    await msg.delete()

    if fmt not in FORMATS:
        await client.send_message(dest, f"❌ Format must be one of: {', '.join(FORMATS)}\nUsage: `{P}extractaudio [format]`")
        return
    if not source:
        await client.send_message(dest, f"Reply to a video with `{P}extractaudio [format]`.")
        return

    media = get_media_info(source)
    if not media or media.get("type") not in ("video", "video_note", "animation", "document"):
        await client.send_message(dest, "Please reply to a video file.")
        return
    if media.get("type") == "document" and not (media.get("mime") or "").startswith("video/"):
        await client.send_message(dest, "The replied file is not a recognized video.")
        return

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        await client.send_message(dest, "❌ FFmpeg and FFprobe are required but were not found.")
        return

    size = int(media.get("size") or 0)
    if size and size > Config.MAX_DL_BYTES:
        await client.send_message(dest, f"❌ Video exceeds the configured download limit ({fmt_bytes(Config.MAX_DL_BYTES)}).")
        return
    free_disk = psutil.disk_usage(str(TEMP)).free
    if size and free_disk < max(40 * 1024 * 1024, int(size * 1.25)):
        await client.send_message(
            dest,
            "❌ Not enough free disk space to download and extract this video.\n"
            f"📹 Video size: {size / (1024 ** 2):.2f} MB",
        )
        return

    user_id = client.me.id
    work_dir = TEMP / f"audio_{msg.id}"
    work_dir.mkdir(parents=True, exist_ok=True)
    input_suffix = Path(media.get("name") or "").suffix or ".mp4"
    input_path = work_dir / f"original{input_suffix}"
    output_path = work_dir / f"extracted.{fmt}"
    status = await client.send_message(dest, "⬇️ Downloading video...")
    start_phase(user_id, "downloading")
    process = None

    try:
        downloaded = await client.download_media(
            source, file_name=str(input_path), progress=progress_cb,
            progress_args=(status, time.time(), [0.0], "Download", "Source video", user_id),
        )
        if not downloaded:
            raise RuntimeError("Telegram did not return a downloaded file.")
        if is_cancelled(user_id):
            raise OperationCancelled()

        actual_input = Path(downloaded)
        if actual_input.stat().st_size == 0:
            raise RuntimeError("Downloaded video is empty.")
        info = await _probe_audio(ffprobe, actual_input)
        target = _target_bytes(fmt, info)
        # The source and output coexist in temp/. Avoid starting an output that cannot fit.
        free_now = psutil.disk_usage(str(TEMP)).free
        if free_now < target + 15 * 1024 * 1024:
            raise RuntimeError(
                f"Not enough free disk space. Estimated output: {target / (1024 ** 2):.2f} MB; "
                f"currently free: {free_now / (1024 ** 2):.2f} MB."
            )

        set_phase(user_id, "extracting")
        started = time.monotonic()
        await safe_edit(status, _status(0, 0, 0, target, fmt))
        process = await asyncio.create_subprocess_exec(
            *_audio_command(ffmpeg, actual_input, output_path, fmt),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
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
                now = time.monotonic()
                if now - last_edit >= 3:
                    last_edit = now
                    try:
                        elapsed_us = int(line.decode(errors="ignore").strip().split("=", 1)[1] or 0)
                    except (ValueError, IndexError):
                        elapsed_us = 0
                    pct = min(99.9, max(0.0, elapsed_us / max(info["duration"] * 1_000_000, 1) * 100))
                    current = output_path.stat().st_size if output_path.exists() else 0
                    await safe_edit(status, _status(pct, now - started, current, target, fmt))

        return_code = await process.wait()
        if return_code != 0:
            raise RuntimeError("FFmpeg audio extraction failed.")
        if not output_path.exists() or output_path.stat().st_size == 0:
            raise RuntimeError("FFmpeg did not create a valid audio file.")

        actual_output = output_path.stat().st_size
        set_phase(user_id, "uploading")
        await safe_edit(status, 
            f"⬆️ Uploading {fmt.upper()} audio...\n"
            f"Output: {fmt_bytes(actual_output)}"
        )
        caption = f"🎵 **Audio extracted**\nFormat: {fmt.upper()}\nSize: {fmt_bytes(actual_output)}"
        upload_args = (status, time.time(), [0.0], "Upload", f"Audio ({fmt.upper()})", user_id)
        if fmt in ("mp3", "m4a"):
            await client.send_audio(
                dest, str(output_path), caption=caption,
                progress=progress_cb, progress_args=upload_args,
            )
        else:
            await client.send_document(
                dest, str(output_path), caption=caption,
                progress=progress_cb, progress_args=upload_args,
            )
        await status.delete()

    except OperationCancelled:
        if process and process.returncode is None:
            process.terminate()
            await process.wait()
        await safe_edit(status, "🛑 Audio extraction cancelled.")
        await asyncio.sleep(3)
        await status.delete()
    except Exception as e:
        try:
            await safe_edit(status, f"❌ Audio extraction failed: `{str(e)[:250]}`")
        except Exception:
            pass
    finally:
        clear(user_id)
        shutil.rmtree(work_dir, ignore_errors=True)
