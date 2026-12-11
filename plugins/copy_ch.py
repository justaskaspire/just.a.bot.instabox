from pyrogram import Client
from pyrogram.filters import chat, media, video, photo 
from pyrogram.types import Message
from pyrogram.errors import FloodWait
from bot import app
from config import Config
import asyncio


# Configure these IDs in .env. Empty source IDs keep this optional feature inactive.
send_media = Config.AUTO_COPY_DEST_CHAT_ID
reply_channel = Config.AUTO_COPY_SOURCE_CHAT_IDS

# Handle para enviar automáticamente cualquier mensaje de multimedia al canal, grupo o usuarios destinatario 
@app.on_message(chat(reply_channel) & media)
async def send_copychanne(client, message):
    try:
        await message.copy(chat_id=send_media)
    except FloodWait as f:
        #Si Telegram pide esperar, esperamos y reintentamos
        await asyncio.sleep(f.value)
        try:
            await message.copy(chat_id=send_media)
        except Exception as e:
            print(f"Error after flood wait on {message.id}: {e}")
    except Exception as e:
        print(f"Error copying message {message.id}: {e}")

