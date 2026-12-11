"""Download public YouTube, Instagram and TikTok media with yt-dlp.

Usage:
  .dl <url>          Download video (up to 720p)
  .dl <url> audio    Extract MP3 audio
  .dl <Instagram/TikTok URL> photo  Download photo posts

Downloads are temporary, serialized, and size-limited for small hosting plans.
"""
import asyncio
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import psutil
from pyrogram import filters
from pyrogram.types import InputMediaPhoto, Message
from yt_dlp import YoutubeDL

from bot import app
from utils.job_queue import queue_job
from config import Config
from utils.progress import fmt_bytes, fmt_eta, progress_cb, make_bar, safe_edit

P = Config.CMD_PREFIX
TEMP = Path("temp")
TEMP.mkdir(exist_ok=True)

MAX_MEDIA_BYTES = 140 * 1024 * 1024
MIN_FREE_BYTES = 100 * 1024 * 1024
DOWNLOAD_LOCK = asyncio.Lock()
ALLOWED_HOSTS = ("youtube.com", "youtu.be", "instagram.com", "tiktok.com")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_PHOTOS = 10


def _validate_url(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in ("http", "https") or not host:
        raise ValueError("Please provide a valid http(s) URL.")
    if not any(host == domain or host.endswith("." + domain) for domain in ALLOWED_HOSTS):
        raise ValueError("Supported platforms: YouTube, Instagram and TikTok.")
    if parsed.username or parsed.password:
        raise ValueError("URLs containing login credentials are not accepted.")
    return raw_url.strip()


def _instagram_cookie_file(work_dir: Path):
    """Return a private temporary Netscape cookie file, if configured."""
    configured_path = os.getenv("INSTAGRAM_COOKIES_FILE", "").strip()
    if configured_path:
        cookie_path = Path(configured_path).expanduser()
        if not cookie_path.is_file():
            raise RuntimeError("INSTAGRAM_COOKIES_FILE is set, but the file does not exist on the host.")
        return cookie_path

    cookie_text = os.getenv("INSTAGRAM_COOKIES", "").strip()
    if not cookie_text:
        return None

    # gallery-dl expects a Netscape-format cookies.txt file, not a raw sessionid.
    first_line = next((line.strip() for line in cookie_text.splitlines() if line.strip()), "")
    if not first_line.startswith("#"):
        raise RuntimeError(
            "INSTAGRAM_COOKIES must contain a Netscape-format cookies.txt export. "
            "A raw sessionid or browser cookie header is not enough."
        )
    cookie_path = work_dir / "instagram_cookies.txt"
    cookie_path.write_text(cookie_text + "\n", encoding="utf-8")
    try:
        cookie_path.chmod(0o600)
    except OSError:
        pass
    return cookie_path


def _download_photos_sync(url: str, work_dir: Path, platform: str):
    """Download still images/slideshows, using Instagram cookies when configured."""
    if platform == "instagram":
        options = [
            "--option", "extractor.instagram.videos=false",
        ]
        cookie_path = _instagram_cookie_file(work_dir)
    else:
        options = [
            "--option", "extractor.tiktok.photos=true",
            "--option", "extractor.tiktok.videos=false",
            "--option", "extractor.tiktok.audio=false",
        ]
        cookie_path = None

    command = [
        sys.executable, "-m", "gallery_dl",
        "--config-ignore", "--no-colors",
        "--directory", str(work_dir.resolve()),
        "--range", f"1-{MAX_PHOTOS}",
    ]
    if cookie_path:
        # gallery-dl's documented --cookies option accepts Netscape cookie files.
        command.extend(["--cookies", str(cookie_path)])
    command.extend([*options, url])

    result = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
    files = sorted(
        (p for p in work_dir.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS),
        key=lambda p: p.name,
    )
    if result.returncode != 0:
        details = (result.stderr or result.stdout or "gallery-dl returned no details").strip()
        lowered = details.lower()
        if platform == "instagram" and (
            "401" in lowered or "unauthorized" in lowered or "login required" in lowered
            or "login page" in lowered or "challenge" in lowered
        ):
            if cookie_path:
                raise RuntimeError(
                    "Instagram rejected the configured session (401). The cookies may be expired, "
                    "invalid, or blocked. Export a fresh Netscape cookies.txt from a logged-in account "
                    "and update INSTAGRAM_COOKIES in Bothosting."
                )
            raise RuntimeError(
                "Instagram rejected the anonymous photo request or requires a login/checkpoint. Configure a valid Netscape "
                "cookies.txt in the Bothosting environment variable INSTAGRAM_COOKIES, then restart "
                "the bot. Do not put Instagram cookies in GitHub or share them in chat."
            )
        if files:
            raise RuntimeError(
                f"gallery-dl stopped after downloading {len(files)} partial image(s); "
                "the incomplete set was not uploaded. " + details[-500:]
            )
        raise RuntimeError(details[-700:])
    if not files:
        details = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(
            f"gallery-dl found no {platform.title()} photos. The post may be private, "
            "login-restricted, unavailable, or the platform may be blocking access. "
            + details[-350:]
        )
    if len(files) > MAX_PHOTOS:
        files = files[:MAX_PHOTOS]
    total_size = sum(p.stat().st_size for p in files)
    if total_size > MAX_MEDIA_BYTES:
        raise RuntimeError(f"Photo set is {fmt_bytes(total_size)}; the limit is {fmt_bytes(MAX_MEDIA_BYTES)}.")
    return [str(p) for p in files]


def _download_sync(url: str, work_dir: Path, mode: str, state: dict):
    def hook(data):
        state["status"] = data.get("status", state.get("status", "downloading"))
        state["downloaded"] = int(data.get("downloaded_bytes") or 0)
        state["total"] = int(data.get("total_bytes") or data.get("total_bytes_estimate") or 0)
        state["speed"] = float(data.get("speed") or 0)
        state["eta"] = data.get("eta")
        state["filename"] = Path(data.get("filename") or "").name

    options = {
        "outtmpl": str(work_dir / "%(title).70s-%(id)s.%(ext)s"),
        "noplaylist": mode != "photo",
        "quiet": True,
        "no_warnings": True,
        "no_color": True,
        "ignoreerrors": False,
        "retries": 2,
        "fragment_retries": 2,
        "socket_timeout": 20,
        "concurrent_fragment_downloads": 1,
        "max_filesize": MAX_MEDIA_BYTES,
        "overwrites": True,
        "cachedir": False,
        "progress_hooks": [hook],
        "restrictfilenames": True,
    }
    if mode == "audio":
        options.update({
            "format": "bestaudio/best",
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "128",
            }],
        })
    else:
        options.update({
            "format": "bv*[height<=720][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/best[height<=720]/best",
            "merge_output_format": "mp4",
        })

    with YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)
        if not info:
            raise RuntimeError("The platform did not return downloadable media.")
        state["title"] = info.get("title") or "Downloaded media"
        state["status"] = "finished"

    files = [p for p in work_dir.iterdir() if p.is_file() and p.stat().st_size > 0]
    if not files:
        raise RuntimeError("The downloader finished but produced no media file.")
    output = max(files, key=lambda p: p.stat().st_mtime)
    if output.stat().st_size > MAX_MEDIA_BYTES:
        raise RuntimeError(
            f"Downloaded file is {fmt_bytes(output.stat().st_size)}; "
            f"the limit is {fmt_bytes(MAX_MEDIA_BYTES)}."
        )
    return str(output)


def _progress_text(state: dict, started: float, mode: str) -> str:
    current = int(state.get("downloaded") or 0)
    total = int(state.get("total") or 0)
    pct = min(99.9, current / total * 100) if total else 0.0
    elapsed = max(0, time.monotonic() - started)
    speed = float(state.get("speed") or 0)
    eta_value = state.get("eta")
    eta = int(eta_value) if eta_value is not None else (
        int((total - current) / speed) if total and speed > 0 else 0
    )
    size_line = f"{fmt_bytes(current)} / {fmt_bytes(total)}" if total else f"{fmt_bytes(current)} downloaded"
    title = state.get("title") or state.get("filename") or "Preparing media…"
    phase = {"audio": "Extracting MP3", "photo": "Downloading Instagram photo(s)"}.get(mode, "Downloading video")
    if state.get("status") == "finished":
        phase = "Preparing upload"
    return (
        f"**{phase}**\n{title[:90]}\n\n"
        f"{make_bar(pct)} **{pct:.1f}%**\n"
        f"📦 Size: {size_line}\n"
        f"🚀 Speed: {fmt_bytes(speed)}/s\n"
        f"⏳ ETA: ~{fmt_eta(eta)}\n"
        f"⏱️ Elapsed: {fmt_eta(elapsed)}\n\n"
        f"Limit: {fmt_bytes(MAX_MEDIA_BYTES)}"
    )


@app.on_message(filters.me & filters.command("dl", prefixes=P))
@queue_job("Social download")
async def cmd_social_download(client, msg: Message):
    args = (msg.text or "").split()
    if len(args) < 2:
        await msg.edit(
            f"**Social media downloader**\n\n"
            f"Usage: `{P}dl <url>` — video; Instagram /p/ auto-detects photos\n"
            f"`{P}dl <url> audio` — MP3 audio\n"
            f"`{P}dl <Instagram/TikTok url> photo` — photo(s)\n\n"
            "Supported: YouTube, Instagram and TikTok."
        )
        return

    try:
        url = _validate_url(args[1])
    except ValueError as exc:
        await msg.edit(f"❌ {exc}")
        return

    host = (urlparse(url).hostname or "").lower()
    path = urlparse(url).path.lower()
    auto_instagram_post = (
        len(args) < 3 and host.endswith("instagram.com") and path.startswith("/p/")
    )
    mode = args[2].lower() if len(args) > 2 else "video"
    # Instagram /p/ links can contain either photos or videos. Try photos first,
    # then fall back to yt-dlp only when gallery-dl finds no photos.
    if auto_instagram_post:
        mode = "photo"
    if mode not in ("video", "audio", "photo"):
        await msg.edit(f"Usage: `{P}dl <url> [audio|photo]`")
        return
    if mode == "video" and "/photo/" in urlparse(url).path.lower():
        mode = "photo"
    if mode == "photo" and not any(
        domain in (urlparse(url).hostname or "").lower()
        for domain in ("instagram.com", "tiktok.com")
    ):
        await msg.edit("❌ Photo mode supports Instagram and TikTok links.")
        return

    if DOWNLOAD_LOCK.locked():
        await msg.edit("⏳ Another social-media download is running. Please try again shortly.")
        return

    free = psutil.disk_usage(str(TEMP)).free
    if free < MIN_FREE_BYTES:
        await msg.edit(
            "❌ Not enough free disk space to start.\n"
            f"Free now: {fmt_bytes(free)}\n"
            f"Required reserve: {fmt_bytes(MIN_FREE_BYTES)}"
        )
        return

    work_dir = TEMP / f"social_{msg.id}"
    work_dir.mkdir(parents=True, exist_ok=True)
    state = {"status": "starting", "downloaded": 0, "total": 0, "speed": 0}
    started = time.monotonic()
    status = await msg.edit("🔎 Checking link and preparing download…")

    try:
        async with DOWNLOAD_LOCK:
            free = psutil.disk_usage(str(TEMP)).free
            if free < MIN_FREE_BYTES:
                raise RuntimeError(f"Only {fmt_bytes(free)} disk space is free; need a {fmt_bytes(MIN_FREE_BYTES)} reserve.")

            if mode == "photo":
                task = asyncio.create_task(
                    asyncio.to_thread(_download_photos_sync, url, work_dir, "tiktok" if "tiktok.com" in (urlparse(url).hostname or "").lower() else "instagram")
                )
                while not task.done():
                    await asyncio.sleep(2)
                    current_photos = [
                        p for p in work_dir.rglob("*")
                        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
                    ]
                    current_size = sum(p.stat().st_size for p in current_photos)
                    await safe_edit(
                        status,
                        f"**Downloading social-media photos**\n"
                        f"📸 Images: {len(current_photos)}/{MAX_PHOTOS} detected\n"
                        f"📦 Downloaded: {fmt_bytes(current_size)}\n"
                        f"⏱️ Elapsed: {fmt_eta(time.monotonic() - started)}"
                    )
                try:
                    result = await task
                except Exception as photo_error:
                    photo_error_text = str(photo_error).lower()
                    requires_instagram_auth = any(
                        marker in photo_error_text
                        for marker in ("401", "unauthorized", "rejected", "login page", "challenge")
                    )
                    if (
                        not auto_instagram_post or requires_instagram_auth
                        or "partial image" in photo_error_text
                    ):
                        raise
                    await safe_edit(
                        status,
                        "ℹ️ No photos found in this Instagram post. Trying video download…"
                    )
                    mode = "video"
                    state.update({"status": "starting", "downloaded": 0, "total": 0, "speed": 0})
                    task = asyncio.create_task(
                        asyncio.to_thread(_download_sync, url, work_dir, "video", state)
                    )
                    while not task.done():
                        await asyncio.sleep(2)
                        await safe_edit(status, _progress_text(state, started, mode))
                    result = await task
            else:
                task = asyncio.create_task(
                    asyncio.to_thread(_download_sync, url, work_dir, mode, state)
                )
                while not task.done():
                    await asyncio.sleep(2)
                    await safe_edit(status, _progress_text(state, started, mode))
                result = await task
            elapsed = time.monotonic() - started

            if mode == "photo":
                outputs = [Path(item) for item in result]
                total_size = sum(item.stat().st_size for item in outputs)
                await safe_edit(
                    status,
                    f"⬆️ Uploading {len(outputs)} photo(s)…\n"
                    f"📦 Total size: {fmt_bytes(total_size)}\n"
                    f"⏱️ Elapsed: {fmt_eta(elapsed)}"
                )
                for offset in range(0, len(outputs), 10):
                    batch = outputs[offset:offset + 10]
                    platform_name = "TikTok" if "tiktok.com" in (urlparse(url).hostname or "").lower() else "Instagram"
                    caption = f"📸 {platform_name} photo(s) · {len(outputs)} item(s)" if offset == 0 else None
                    if len(batch) == 1:
                        await client.send_photo(msg.chat.id, str(batch[0]), caption=caption)
                    else:
                        media = [
                            InputMediaPhoto(str(item), caption=caption if i == 0 else None)
                            for i, item in enumerate(batch)
                        ]
                        await client.send_media_group(msg.chat.id, media)
                await safe_edit(
                    status,
                    f"✅ **{platform_name} photo download completed**\n"
                    f"Photos: **{len(outputs)}**\n"
                    f"Total size: **{fmt_bytes(total_size)}**\n"
                    f"Total time: **{fmt_eta(time.monotonic() - started)}**"
                )
                return

            output = Path(result)
            size = output.stat().st_size
            await safe_edit(status, f"⬆️ Uploading…\n📦 File size: {fmt_bytes(size)}\n⏱️ Elapsed: {fmt_eta(elapsed)}")
            caption = (
                f"🎵 **Social media audio**\nSize: {fmt_bytes(size)}"
                if mode == "audio"
                else f"🎬 **Social media video**\nSize: {fmt_bytes(size)}"
            )
            upload_args = (status, time.time(), [0.0], "Upload", output.name, client.me.id)
            if mode == "audio":
                await client.send_audio(
                    msg.chat.id, str(output), caption=caption,
                    progress=progress_cb, progress_args=upload_args,
                )
            else:
                await client.send_video(
                    msg.chat.id, str(output), caption=caption,
                    supports_streaming=True,
                    progress=progress_cb, progress_args=upload_args,
                )

            await safe_edit(
                status,
                f"✅ **Download completed**\n"
                f"File: `{output.name[:80]}`\n"
                f"Size: **{fmt_bytes(size)}**\n"
                f"Total time: **{fmt_eta(time.monotonic() - started)}**"
            )

    except Exception as exc:
        error = str(exc).replace("`", "'")
        if "max-filesize" in error.lower() or "file is larger than" in error.lower():
            error = f"Media exceeds the {fmt_bytes(MAX_MEDIA_BYTES)} download limit."
        elif "sign in" in error.lower() or "cookies" in error.lower():
            error = "This post requires sign-in or cookies. Login-protected downloads are not enabled."
        elif "javascript" in error.lower() or "challenge" in error.lower():
            error = "The platform's download check could not be completed. YouTube may require an updated JavaScript runtime or extractor."
        await safe_edit(status, f"❌ **Download failed**\n`{error[:500]}`")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
