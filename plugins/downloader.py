"""
plugins/downloader.py — Download media from Telegram.

Comandos:
  .get         — Reply to a media message to download it and send it here.
                 Also accepts .get <url_t.me> to download from another chat.
  .batch <url> <end_id>
               — Download messages from the URL's msg_id through end_id (max 50).

La descarga solo funciona cuando Telegram permite acceder al contenido.
Los mensajes con protección de contenido pueden estar restringidos por Telegram.
"""
import asyncio
import shutil
import time
import os
import logging
import psutil
from pathlib import Path

from pyrogram import filters
from pyrogram.errors import FloodWait, ChannelPrivate, PeerIdInvalid, RPCError
from pyrogram.types import Message

from bot import app
from utils.job_queue import queue_job
from config import Config
from utils.progress import progress_cb, fmt_bytes, fmt_eta, make_bar, fmt_speed
from utils.helpers import (
    parse_tg_url, get_media_info, safe_filename, unique_path, first_url
)
from utils.cancel_state import (
    start_phase, set_phase, get_phase, is_cancelled,
    request_cancel, clear as clear_cancel,
    OperationCancelled,
)

logger = logging.getLogger(__name__)


P      = Config.CMD_PREFIX
TEMP   = Path("temp")
MAX_B  = Config.MAX_DL_BYTES
MAX_R  = 500   # máximo mensajes por .batch

TEMP.mkdir(exist_ok=True)


# ══════════════════════════════════════════════════════════════════════════════
# Helpers internos
# ══════════════════════════════════════════════════════════════════════════════

def _initial_status(size: int, fname: str = "") -> str:
    s = fmt_bytes(size) if size else "?"
    bar = make_bar(0)
    cpu  = psutil.cpu_percent(interval=None)
    ram  = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    name_line = f"file: `{fname}`\n" if fname else ""

    return (
        f"{name_line}"
        f"{bar}\n"
        f"status: #Download \n"
        f"Size:  {s}\n"
        f"speed: ~ - (ETA: ~ 0:0)\n"
        f"<blockquote>CPU: {cpu:.1f}% | "
        f"FREE {fmt_bytes(disk.free)} | "
        f"RAM {ram.percent:.1f}%</blockquote>"
    )


def _upload_status(size: int, fname: str = "") -> str:
    s = fmt_bytes(size)
    bar = make_bar(0)
    cpu  = psutil.cpu_percent(interval=None)
    ram  = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    name_line = f"file: `{fname}`\n" if fname else ""

    return (
        f"{name_line}"
        f"{bar}\n"
        f"status: #upload \n"
        f"Size:  {s}\n"
        f"speed: ~ - (ETA: ~ 0:0)\n"
        f"<blockquote>CPU: {cpu:.1f}% | "
        f"FREE {fmt_bytes(disk.free)} | "
        f"RAM {ram.percent:.1f}%</blockquote>"
    )

async def _send_media(client, chat_id: int, path: str,
                      media_type: str, caption: str,
                      status_msg, t0: float, 
                      custom_name: str = None,
                      user_id: int = None):
                          
    if user_id and is_cancelled(user_id):
        raise OperationCancelled("Cancelled before upload")
    """Sube archivos a Telegram con miniatura y duración para videos."""
    last = [0.0]

    # añadir el nombre del custom si éxite 
    file_name = custom_name if custom_name else Path(path).name


    def prog_args():
        return dict(
            progress=progress_cb,
            progress_args=(status_msg, t0, last, "Upload", file_name, user_id),
        )

    cap = {"caption": caption} if caption else {}
    
    # Añadir duración al caption si existe
    caption_video = custom_name or caption or ""

    if media_type == "video":
        return await client.send_video(
            chat_id, path, caption=caption_video,
            file_name=file_name, **prog_args()
        )

    if media_type == "audio":
        return await client.send_audio(
            chat_id, path, file_name=file_name, **cap, **prog_args()
        )
    if media_type == "photo":
        return await client.send_photo(chat_id, path, **cap, **prog_args())
    if media_type == "voice":
        return await client.send_voice(chat_id, path, **prog_args())
    if media_type == "video_note":
        return await client.send_video_note(chat_id, path, **prog_args())
    if media_type == "animation":
        return await client.send_animation(chat_id, path, **cap, **prog_args())
    if media_type == "sticker":
        return await client.send_sticker(chat_id, path)
    # default: document (preserves original filename)
    return await client.send_document(
        chat_id, path,
        file_name=file_name,
        **cap, **prog_args()
    )


async def _warm_private_peer(client, chat_id: int) -> bool:
    """Load a private channel peer into Pyrogram's session cache."""
    if not isinstance(chat_id, int) or not str(chat_id).startswith("-100"):
        return True

    async for dialog in client.get_dialogs():
        if dialog.chat.id == chat_id:
            return True
    return False


async def _download_and_send(client, source_msg: Message,
                              dest_chat: int, status_msg: Message,
                              label: str = "",
                              custom_name: str = None):
    """
    Core routine: download media from source_msg, upload to dest_chat.
    Edits status_msg throughout.  Returns True on success.
    """
    media = get_media_info(source_msg)

    # Respect the configured maximum size when Telegram provides a file size.
    if media and media.get("size", 0) > MAX_B:
        await status_msg.edit(
            f"**File is too large:** `{fmt_bytes(media['size'])}`. "
            f"Configured limit: `{fmt_bytes(MAX_B)}`."
        )
        return False

    # ── Text-only message ────────────────────────────────────────────────────
    if not media:
        text = source_msg.text or source_msg.caption or "(no content)"
        prefix = f"📝 **{label}**\n\n" if label else "📝 "
        await status_msg.edit(prefix + text)
        return True
        # ── Determinar el nombre del archivo ─────────────────────────────────────
    if custom_name:
        # Usar nombre personalizado
        # Asegurar que tenga la extensión correcta
        original_ext = Path(media["name"]).suffix
        custom_path = Path(custom_name)
        
        # Si el usuario no puso extensión, añadir la original
        if not custom_path.suffix and original_ext:
            fname = f"{custom_name}{original_ext}"
        else:
            fname = custom_name
        
        logger.info(f"Nombre personalizado: {fname}")
    else:
        # Usar nombre original
        fname = media["name"]
    
    fname   = safe_filename(fname)              # ◄── Limpiar caracteres raros
    out_dir = TEMP / str(status_msg.id)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = unique_path(out_dir, fname)
    user_id = client.me.id
    start_phase(user_id, "downloading")

    # ── Show initial download status ─────────────────────────────────────────
    await status_msg.edit(
        _initial_status(media["size"], fname)
    )
        

    t_dl = time.time()
    last_dl = [0.0]

    try:
        # ── Download ─────────────────────────────────────────────────────────
        downloaded = await client.download_media(
            source_msg,
            file_name=str(out_path),
            progress=progress_cb,
            progress_args=(status_msg, t_dl, last_dl, "Download", fname, user_id),
        )
        if is_cancelled(user_id):
            raise OperationCancelled("Cancelled after download")

        if not downloaded:
            await status_msg.edit("**download_media returned None**")
            return False
            

        dl_path   = Path(downloaded)
        file_size = dl_path.stat().st_size
        caption   = source_msg.caption or ""
        
        set_phase(user_id, "uploading")
        await status_msg.edit(
            _upload_status(file_size, fname)
        )

        t_ul = time.time()

        # #aqui sube el vídeo al caht original del usuario 
        await _send_media(client, dest_chat, str(dl_path),
                          media["type"], caption, status_msg, t_ul,
                          custom_name=fname,
                          user_id=user_id)

        # ── Fin de subida normal ─────────────────────────────────────────────
        total_s = int(time.time() - t_dl)
        m, s = divmod(total_s, 60)
        time_str = f"{m}m {s:02d}s" if m else f"{s}s"

        await status_msg.edit(
            f"**Completed!**\n\n"
            f"Name: `{dl_path.name}`\n"
            f"**Size:** `{fmt_bytes(file_size)}`\n"
            f"**Total time:** `{time_str}`"
        )
        await asyncio.sleep(10)
        await status_msg.delete()
        return True
        
    except OperationCancelled:
        # #aqui: Aquí decides el mensaje según la fase
        phase = get_phase(user_id)
        if not phase:
            msg = "**Operation cancelled**"
        elif phase == "downloading":
            msg = " **Download cancelled**"
        else:
            msg = "**Upload cancelled**"

        await status_msg.edit(msg)
        await asyncio.sleep(2)
        await status_msg.delete()
    
    except FloodWait as e:
        await status_msg.edit(f" **Flood wait:** wait `{e.value}s` and try again.")
        return False
    except ChannelPrivate:
        await status_msg.edit("**Private channel** — join the channel first, then try again.")
        return False
    except (PeerIdInvalid, ValueError) as e:
        await status_msg.edit(f"**Chat not found:** `{e}`")
        return False
    except RPCError as e:
        await status_msg.edit(f"**Error RPC:** `{e}`")
        return False
    except Exception as e:
        await status_msg.edit(f"**Unexpected error:** `{e}`")
        return False
    finally:
        if user_id:
            clear_cancel(user_id)
        shutil.rmtree(out_dir, ignore_errors=True)


# ══════════════════════════════════════════════════════════════════════════════
# .get
# ══════════════════════════════════════════════════════════════════════════════
@app.on_message(filters.me & filters.command("get", prefixes=P))
@queue_job("Telegram download")
async def cmd_get(client, msg: Message):
    await msg.delete()

    dest = msg.chat.id
    args = msg.text.split(None, 2)  # .get <url|nombre> [nombre]

    url_arg = None
    custom_name = None

    # ── Parsear argumentos ────────────────────────────────────────────────────
    if len(args) >= 2:
        first_arg = args[1].strip()

        # Si el primer argumento es una URL
        if "t.me" in first_arg or "telegram.me" in first_arg:
            url_arg = first_arg
            # El segundo argumento (si existe) es el nombre personalizado
            if len(args) >= 3:
                custom_name = args[2].strip().strip('"').strip("'")
        else:
            # No es URL → es nombre personalizado (para reply)
            custom_name = first_arg
            if len(args) >= 3:
                # Unir si tiene espacios
                custom_name = f"{args[1].strip()} {args[2].strip()}"

    # ── Resolve source message ────────────────────────────────────────────────
    source = None

    if url_arg:
        url = first_url(url_arg) or (url_arg if "t.me" in url_arg else None)
        if url:
            try:
                info = parse_tg_url(url)
                if not await _warm_private_peer(client, info["chat_id"]):
                    raise ValueError(
                        "This private channel was not found in the account's dialogs. "
                        "Make sure the userbot account has joined the channel."
                    )
                source = await client.get_messages(info["chat_id"], info["msg_id"])
            except Exception as e:
                note = await client.send_message(dest, f"❌ **Error resolving URL:** `{e}`")
                await asyncio.sleep(6); await note.delete(); return
        else:
            note = await client.send_message(dest, "❌ Unrecognized URL. Use `https://t.me/...`")
            await asyncio.sleep(6); await note.delete(); return

    elif msg.reply_to_message:
        source = msg.reply_to_message
        if not get_media_info(source):
            text = source.text or source.caption or ""
            url = first_url(text)
            if url:
                try:
                    info = parse_tg_url(url)
                    if not await _warm_private_peer(client, info["chat_id"]):
                        raise ValueError(
                            "This private channel was not found in the account's dialogs. "
                            "Make sure the userbot account has joined the channel."
                        )
                    source = await client.get_messages(info["chat_id"], info["msg_id"])
                except Exception:
                    pass
    else:
        note = await client.send_message(
            dest,
            f"❓ **Usage:**\n"
            f"• Reply to a message with `{P}get`\n"
            f"• `{P}get https://t.me/canal/id`\n"
            f"• `{P}get https://t.me/canal/id nuevo_nombre.mp4`\n"
            f"• Reply to a message and use `{P}get nuevo_nombre.mp4`"
        )
        await asyncio.sleep(8); await note.delete(); return

    if not source or source.empty:
        note = await client.send_message(dest, "❌ **Message not found or empty.**")
        await asyncio.sleep(6); await note.delete(); return

    # Post status message and start
    status = await client.send_message(dest, "🔍 **Analyzing message...**")
    await _download_and_send(
        client, source, dest, status,
        custom_name=custom_name
    )


# ══════════════════════════════════════════════════════════════════════════════
# .batch <url> <end_msg_id>
# ══════════════════════════════════════════════════════════════════════════════
@app.on_message(filters.me & filters.command("batch", prefixes=P))
@queue_job("Telegram batch download")
async def cmd_batch(client, msg: Message):
    await msg.delete()
    dest = msg.chat.id
    args = msg.text.split()

    if len(args) < 3:
        note = await client.send_message(
            dest,
            f"❓ **Usage:** `{P}batch https://t.me/canal/start_id end_id`\n"
            f"Maximum {MAX_R} messages per request."
        )
        await asyncio.sleep(8); await note.delete(); return

    url_arg = args[1]
    try:
        end_id = int(args[2])
        info   = parse_tg_url(url_arg)
        if not await _warm_private_peer(client, info["chat_id"]):
            raise ValueError(
                "This private channel was not found in the account's dialogs. "
                "Make sure the userbot account has joined the channel."
            )
    except Exception as e:
        note = await client.send_message(dest, f"❌ **Invalid argument:** `{e}`")
        await asyncio.sleep(6); await note.delete(); return

    start_id = info["msg_id"]
    chat_id  = info["chat_id"]

    if end_id < start_id:
        note = await client.send_message(dest, "❌ **end_id** must be greater than or equal to the URL message ID.")
        await asyncio.sleep(6); await note.delete(); return

    total = min(end_id - start_id + 1, MAX_R)
    ids   = list(range(start_id, start_id + total))

    status = await client.send_message(
        dest,
        f"**Batch download**\n\n"
        f"**Messages:** `{total}`\n"
        f"Chat: `{chat_id}`\n"
        f"Starting..."
    )

    ok = err = 0
    for i, mid in enumerate(ids, 1):
        try:
            source = await client.get_messages(chat_id, mid)
            if source and not source.empty:
                sub = await client.send_message(dest, f"🔍 `[{i}/{total}]` Analyzing message `{mid}`...")
                succeeded = await _download_and_send(
                    client, source, dest, sub, label=f"Message {mid}"
                )
                if succeeded:
                    ok += 1
                else:
                    err += 1
            else:
                err += 1
        except Exception as e:
            err += 1
            note = await client.send_message(dest, f"⚠️ `msg {mid}`: `{e}`")
            await asyncio.sleep(4); await note.delete()

        # Throttle between messages
        if i < total:
            await asyncio.sleep(1.5)

    await status.edit(
        f"**Batch completed**\n\n"
        f"**OK:** `{ok}`\n"
        f"**Errors:** `{err}`\n"
        f"**Total:** `{total}`"
    )
    await asyncio.sleep(15)
    await status.delete()
