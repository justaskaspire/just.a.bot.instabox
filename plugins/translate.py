"""Online message translation through MyMemory.

Source-language detection is local and lightweight (langdetect); translation is
online only. MyMemory accepts at most 500 UTF-8 bytes per request.
"""
import asyncio
import html

import aiohttp
from langdetect import DetectorFactory, LangDetectException, detect
from pyrogram import enums, filters
from pyrogram.types import Message

from bot import app
from config import Config

P = Config.CMD_PREFIX
API_URL = "https://api.mymemory.translated.net/get"
MAX_INPUT_CHARS = 4500
MAX_REQUEST_BYTES = 480
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15, connect=7)
DetectorFactory.seed = 0


class TranslationError(RuntimeError):
    """MyMemory request or translation failed."""


def _detect_source(text: str) -> str:
    try:
        language = detect(text)
    except LangDetectException as exc:
        raise TranslationError(
            "Could not identify the message language. Try a longer text."
        ) from exc

    # MyMemory uses standard language codes; normalize common detector variants.
    aliases = {
        "zh-cn": "zh-CN",
        "zh-tw": "zh-TW",
        "iw": "he",
        "in": "id",
    }
    return aliases.get(language.lower(), language)


def _split_utf8(text: str, max_bytes: int = MAX_REQUEST_BYTES) -> list[str]:
    """Split on word boundaries while keeping each request below MyMemory's limit."""
    chunks = []
    remaining = text.strip()

    while remaining:
        if len(remaining.encode("utf-8")) <= max_bytes:
            chunks.append(remaining)
            break

        piece = ""
        last_space = -1
        for index, char in enumerate(remaining):
            candidate = piece + char
            if len(candidate.encode("utf-8")) > max_bytes:
                break
            piece = candidate
            if char.isspace():
                last_space = index

        if not piece:
            raise TranslationError("A character exceeds the provider's request limit.")
        if len(piece) < len(remaining) and last_space > 0:
            piece = remaining[:last_space].rstrip()
            consumed = last_space
        else:
            consumed = len(piece)

        chunks.append(piece)
        remaining = remaining[consumed:].lstrip()

    return chunks


async def _translate_chunk(
    session: aiohttp.ClientSession, text: str, source: str, target: str
) -> str:
    params = {
        "q": text,
        "langpair": f"{source}|{target}",
        "mt": "1",
    }
    try:
        async with session.get(API_URL, params=params) as response:
            if response.status == 429:
                raise TranslationError("MyMemory rate limit reached. Try again later.")
            if response.status != 200:
                raise TranslationError(f"MyMemory returned HTTP {response.status}.")
            data = await response.json(content_type=None)
    except asyncio.TimeoutError as exc:
        raise TranslationError("MyMemory request timed out.") from exc
    except aiohttp.ClientError as exc:
        raise TranslationError("Could not connect to MyMemory.") from exc
    except (ValueError, aiohttp.ContentTypeError) as exc:
        raise TranslationError("MyMemory returned an invalid response.") from exc

    if not isinstance(data, dict):
        raise TranslationError("MyMemory returned an unexpected response.")
    if data.get("quotaFinished"):
        raise TranslationError("MyMemory daily free quota has been used up.")

    status = data.get("responseStatus")
    if status != 200:
        detail = str(data.get("responseDetails") or "Translation was rejected.")
        raise TranslationError(detail[:180])

    translated = (data.get("responseData") or {}).get("translatedText")
    if not isinstance(translated, str) or not translated.strip():
        raise TranslationError("MyMemory returned an empty translation.")
    return translated.strip()


async def _translate_text(text: str, target: str) -> tuple[str, str]:
    source = _detect_source(text)
    if source.lower() == target.lower():
        return text, source

    chunks = _split_utf8(text)
    translated_chunks = []
    async with aiohttp.ClientSession(
        timeout=REQUEST_TIMEOUT,
        headers={"Accept": "application/json"},
    ) as session:
        for index, chunk in enumerate(chunks):
            if index:
                await asyncio.sleep(0.35)
            translated_chunks.append(
                await _translate_chunk(session, chunk, source, target)
            )

    return " ".join(translated_chunks), source


@app.on_message(filters.me & filters.command("translate", prefixes=P))
async def cmd_translate(_, msg: Message):
    args = (msg.text or "").split()
    target = "en"
    if len(args) > 1:
        if args[1].lower() == "ru":
            target = "ru"
        else:
            await msg.edit(f"Usage: {P}translate [ru] — reply to a message.")
            return

    replied = msg.reply_to_message
    if not replied:
        await msg.edit(f"Reply to a message and use {P}translate. Add 'ru' for Russian.")
        return

    # Translate text or a media caption only. Never download or OCR media.
    source_text = replied.text or replied.caption
    if not source_text or not source_text.strip():
        await msg.edit("❌ The replied message has no text or caption to translate.")
        return

    source_text = source_text.strip()
    if len(source_text) > MAX_INPUT_CHARS:
        await msg.edit(
            f"❌ Message is too long ({len(source_text)} characters). "
            f"Current limit: {MAX_INPUT_CHARS} characters."
        )
        return

    await msg.edit("🌐 Translating with MyMemory...")
    try:
        translated, detected = await _translate_text(source_text, target)
        language_note = f"\n\nDetected: <code>{html.escape(detected)}</code>"
        heading = "🇷🇺 Russian translation" if target == "ru" else "🇬🇧 English translation"
        output = f"<b>{heading}</b>{language_note}\n\n{html.escape(translated)}"
        if len(output) > 4096:
            shortened = translated
            while len(html.escape(shortened)) > 3800:
                shortened = shortened[: max(1, int(len(shortened) * 0.8))]
            output = (
                f"<b>{heading}</b>{language_note}\n\n{html.escape(shortened)}"
                "\n\n<i>Translation shortened to fit Telegram.</i>"
            )
        await msg.edit(output, parse_mode=enums.ParseMode.HTML, disable_web_page_preview=True)
    except TranslationError as exc:
        await msg.edit(f"❌ {html.escape(str(exc))[:900]}")
    except Exception as exc:
        await msg.edit(f"❌ Translation failed: {html.escape(str(exc)[:250])}")
