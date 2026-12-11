"""Inspect Telegram messages and probe video files with FFprobe when available."""
import asyncio
import json
import shutil
import time
from datetime import timezone
from html import escape
from pathlib import Path

from pyrogram import filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from bot import app
from config import Config

P = Config.CMD_PREFIX
TEMP = Path("temp")
TEMP.mkdir(exist_ok=True)

_MEDIA_FIELDS = (
    ("video", "Video", ("file_name", "file_size", "mime_type", "duration", "width", "height", "file_id", "file_unique_id")),
    ("photo", "Photo", ("file_size", "width", "height", "file_id", "file_unique_id")),
    ("document", "Document", ("file_name", "file_size", "mime_type", "file_id", "file_unique_id")),
    ("audio", "Audio", ("file_name", "file_size", "mime_type", "duration", "performer", "title", "file_id", "file_unique_id")),
    ("voice", "Voice message", ("file_size", "duration", "mime_type", "file_id", "file_unique_id")),
    ("video_note", "Video note", ("file_size", "duration", "length", "file_id", "file_unique_id")),
    ("animation", "Animation", ("file_name", "file_size", "mime_type", "duration", "width", "height", "file_id", "file_unique_id")),
    ("sticker", "Sticker", ("file_size", "width", "height", "emoji", "set_name", "is_animated", "is_video", "file_id", "file_unique_id")),
    ("contact", "Contact", ("phone_number", "first_name", "last_name", "user_id")),
    ("location", "Location", ("latitude", "longitude")),
    ("venue", "Venue", ("title", "address")),
)

VIDEO_EXTENSIONS = {
    ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi",
    ".mpeg", ".mpg", ".ts", ".3gp", ".m2ts", ".ogv",
}


def _size(value):
    if value is None:
        return "Unavailable"
    value = int(value)
    if value < 1024:
        return f"{value} B"
    if value < 1024 ** 2:
        return f"{value / 1024:.2f} KB"
    if value < 1024 ** 3:
        return f"{value / 1024 ** 2:.2f} MB"
    return f"{value / 1024 ** 3:.2f} GB"


def _bitrate(value):
    try:
        rate = int(value)
    except (TypeError, ValueError):
        return None
    if rate >= 1_000_000:
        return f"{rate / 1_000_000:.2f} Mbps"
    return f"{rate / 1000:.1f} kbps"


def _rate(value):
    if not value or value in ("0/0", "N/A"):
        return None
    try:
        if "/" in str(value):
            numerator, denominator = value.split("/", 1)
            denominator = float(denominator)
            if denominator == 0:
                return None
            result = float(numerator) / denominator
        else:
            result = float(value)
        return f"{result:.3f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _sender(message):
    user = message.from_user
    if user:
        name = " ".join(part for part in (user.first_name, user.last_name) if part) or "Unknown"
        return name, f"User ID: {user.id}" + (f" | @{user.username}" if user.username else "")
    chat = message.sender_chat
    if chat:
        return chat.title or "Channel sender", f"Sender chat ID: {chat.id}"
    return "Hidden / unavailable", "Telegram did not expose sender details"


def _forward_source(message):
    if message.forward_from:
        user = message.forward_from
        name = " ".join(part for part in (user.first_name, user.last_name) if part) or "User"
        return f"{name} (ID: {user.id})" + (f" | @{user.username}" if user.username else "")
    if message.forward_from_chat:
        chat = message.forward_from_chat
        return f"{chat.title or 'Chat'} (ID: {chat.id})"
    if message.forward_sender_name:
        return f"Hidden sender: {message.forward_sender_name}"
    if message.forward_date:
        return "Original sender details hidden by Telegram"
    return "No (not marked as forwarded)"


def _message_link(message):
    try:
        link = message.link
        if link:
            return link
    except Exception:
        pass
    username = getattr(message.chat, "username", None)
    if username:
        return f"https://t.me/{username}/{message.id}"
    return None


def _media_object(message):
    for attr, label, fields in _MEDIA_FIELDS:
        obj = getattr(message, attr, None)
        if obj is not None:
            return attr, label, obj, fields
    return None, None, None, ()


def _media_block(message):
    attr, label, obj, fields = _media_object(message)
    if obj is None:
        return ["<b>📎 MEDIA</b>", "No attached media object detected"]
    lines = [f"<b>📎 MEDIA — {escape(label)}</b>"]
    for field in fields:
        raw = getattr(obj, field, None)
        if raw is None or raw == "":
            continue
        display = "Size" if field == "file_size" else field.replace("_", " ").title()
        if field == "file_size":
            raw = _size(raw)
        elif field in ("file_id", "file_unique_id"):
            raw = str(raw)
            if len(raw) > 90:
                raw = raw[:87] + "..."
        lines.append(f"{escape(display)}: {escape(str(raw))}")
    return lines


def _is_video(message, attr, obj):
    if attr in ("video", "video_note", "animation"):
        return True
    if attr == "document":
        mime = (getattr(obj, "mime_type", None) or "").lower()
        name = getattr(obj, "file_name", None) or ""
        return mime.startswith("video/") or Path(name).suffix.lower() in VIDEO_EXTENSIONS
    return False


def _text_block(message):
    text = message.text or message.caption or ""
    if not text:
        return ["<b>📝 TEXT</b>", "No text or caption"]
    words = len(text.split())
    lines = len(text.splitlines()) or 1
    preview = text if len(text) <= 900 else text[:900] + "… [truncated]"
    entities = message.entities or message.caption_entities or []
    links = []
    for entity in entities:
        url = getattr(entity, "url", None)
        if url:
            links.append(url)
        elif str(getattr(entity, "type", "")).lower().endswith("url"):
            links.append(text[entity.offset:entity.offset + entity.length])
    result = [
        "<b>📝 TEXT / CAPTION</b>",
        f"Characters: {len(text)} | Words: {words} | Lines: {lines}",
        f"Links: {len(links)}",
        f"<pre>{escape(preview)}</pre>",
    ]
    for link in links[:5]:
        result.append(f"• {escape(link[:180])}")
    if len(links) > 5:
        result.append(f"… and {len(links) - 5} more")
    return result


async def inspect_message(client, msg: Message):
    target = msg.reply_to_message
    if not target:
        await msg.edit(f"Reply to any Telegram message with <code>{escape(P)}inspect</code>.")
        return

    sender_name, sender_detail = _sender(target)
    chat = target.chat
    chat_type = getattr(chat.type, "value", str(chat.type)).replace("_", " ").title()
    date = target.date.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") if target.date else "Unavailable"
    link = _message_link(target)
    attr, label, obj, _ = _media_object(target)

    lines = [
        "<b>🔍 MESSAGE INSPECTOR</b>",
        "",
        "<b>👤 SENDER</b>",
        escape(sender_name),
        escape(sender_detail),
        "",
        "<b>💬 CHAT</b>",
        f"Name: {escape(chat.title or chat.first_name or chat.username or 'Private chat')}",
        f"Type: {escape(chat_type)}",
        f"Chat ID: <code>{chat.id}</code>",
        f"Message ID: <code>{target.id}</code>",
        f"Date: {escape(date)}",
        f"Forwarded: {escape(_forward_source(target))}",
    ]
    if link:
        lines.append(f'Link: <a href="{escape(link, quote=True)}">Open message</a>')
    lines.extend(["", *_media_block(target), "", *_text_block(target)])

    await msg.edit("\n".join(lines), parse_mode=ParseMode.HTML, disable_web_page_preview=True)

