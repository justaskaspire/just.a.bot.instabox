import asyncio
from pyrogram import filters
from pyrogram.errors import MessageDeleteForbidden, RPCError
from pyrogram.types import Message

from bot import app
from config import Config

P = Config.CMD_PREFIX

    
# ── .del ──────────────────────────────────────────────────────────────────────
@app.on_message(filters.me & filters.command("del", prefixes=P))
async def cmd_del(client, msg: Message):
    """
    Delete messages from any chat.
    
    Uso:
      .del                            - Delete the replied-to message
      .del <chat_id> <start> <end>    - Delete a range of messages (máx 5,000)
                                        Ej: .del -100123456789 20 30
    """
    args = msg.text.split()
    
    # ── Caso 1: Eliminar mensaje respondido ──────────────────────────────
    if len(args) == 1 and msg.reply_to_message:
        tasks = [msg.delete()]
        tasks.append(msg.reply_to_message.delete())
        await asyncio.gather(*tasks, return_exceptions=True)
        return
    
    # ── Caso 2: Eliminar rango de mensajes por IDs ──────────────────────
    if len(args) >= 4:
        try:
            chat_id = int(args[1])
            start_id = int(args[2])
            end_id = int(args[3])
            
            # Si start > end, intercambiar
            if start_id > end_id:
                start_id, end_id = end_id, start_id
            
            total_mensajes = end_id - start_id + 1
            
            # Limitar a 5,000 mensajes por seguridad
            if total_mensajes > 5000:
                note = await client.send_message(
                    msg.chat.id,
                    f"Maximum **5,000 messages** per range.\n"
                    f"IDs: `{start_id}` → `{end_id}` ({total_mensajes} mensajes)"
                )
                await asyncio.sleep(5)
                await note.delete()
                await msg.delete()
                return
            
            # Obtener lista de IDs
            ids = list(range(start_id, end_id + 1))
            
            # Eliminar mensajes en lotes de 100
            deleted = 0
            note = await client.send_message(
                msg.chat.id,
                f"Deleting **{total_mensajes}** messages...\n"
                f"Range: `{start_id}` → `{end_id}`"
            )
            
            for i in range(0, len(ids), 100):
                chunk = ids[i:i+100]
                try:
                    await client.delete_messages(chat_id, chunk)
                    deleted += len(chunk)
                    await asyncio.sleep(0.5)
                    
                    # Actualizar progreso cada 500 mensajes
                    if deleted % 500 == 0:
                        await note.edit(
                            f"Deleting... `{deleted}` / `{total_mensajes}` mensajes\n"
                            f"Progress: `{deleted/total_mensajes*100:.1f}%`"
                        )
                        
                except Exception as e:
                    await client.send_message(
                        msg.chat.id,
                        f" Error deleting batch: `{e}`"
                    )
            
            await note.edit(
                f"Deleted **{deleted}** mensajes\n"
                f"Range: `{start_id}` → `{end_id}`\n"
                f"Chat: `{chat_id}`"
            )
            await asyncio.sleep(5)
            await note.delete()
            await msg.delete()
            return
            
        except ValueError:
            await msg.edit("❌ Invalid IDs. Use numbers. Ej: `.del -100123456789 20 30`")
            await asyncio.sleep(5)
            await msg.delete()
            return
    
    # ── Caso 3: Sin argumentos ni respuesta ──────────────────────────────
    if len(args) == 1 and not msg.reply_to_message:
        help_text = """
**How to use .del:**

**Delete the replied-to message:**
   `.del`

**Delete a message range (max 5,000):**
   `.del -100123456789 20 30`
   `.del -100123456789 30 20`  (también funciona)

**How to get the chat_id:**
   `.id`  - Shows the current chat ID
        """
        await msg.edit(help_text)
        await asyncio.sleep(10)
        await msg.delete()
