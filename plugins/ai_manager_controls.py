"""Controls for the multi-provider .ai manager."""
import re

from pyrogram import StopPropagation, filters
from pyrogram.enums import ParseMode
from pyrogram.types import Message

from bot import app
from config import Config
from ai.manager import set_provider, status_text

P = Config.CMD_PREFIX
_CONTROL_PATTERN = re.compile(
    rf"^{re.escape(P)}ai\s+(?:use(?:\s+\S+)?|status|providers)\s*$",
    re.IGNORECASE,
)


@app.on_message(filters.me & filters.regex(_CONTROL_PATTERN), group=-1)
async def ai_manager_controls(_, msg: Message):
    text = (msg.text or msg.caption or "").strip()
    parts = text.split()
    action = parts[1].lower() if len(parts) > 1 else ""

    if action == "use":
        if len(parts) != 3:
            await msg.edit(
                f"Usage: <code>{P}ai use groq</code>, "
                f"<code>{P}ai use gemini</code>, or <code>{P}ai use auto</code>"
            )
        else:
            try:
                selected = set_provider(msg.chat.id, parts[2])
                if selected == "auto":
                    await msg.edit("✅ AI mode set to <b>AUTO</b>. The manager will try configured providers in order and fall back when needed.")
                else:
                    await msg.edit(
                        f"✅ AI provider pinned to <b>{selected.title()}</b>. "
                        "This chat will use only that provider until you switch back to AUTO."
                    )
            except ValueError as exc:
                await msg.edit(f"❌ {str(exc)}")
    else:
        await msg.edit(status_text(msg.chat.id), parse_mode=ParseMode.HTML)
    raise StopPropagation
