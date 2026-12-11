"""
plugins/forwarder.py — Reenviar mensajes sin citar la fuente original.

Comandos:
  .ren <url> <end_id> — Reenvía mensajes desde el ID del enlace hasta end_id
                        Ej: .ren https://t.me/canal/1 20
  
  .ren <url>          — Reenvía solo el mensaje del enlace
  
  .renfull <url> <end_id> — Reenvía INCLUYendo la fuente (cita original)

Características:
  • Sin citar el canal/grupo origen
  • Auto flood wait (espera automática y reintenta)
  • Límite de 200 mensajes por lote
  • Muestra progreso en tiempo real
"""
import asyncio
import time
import random
from typing import Optional, Tuple

from pyrogram import filters
from pyrogram.errors import FloodWait, RPCError, PeerIdInvalid
from pyrogram.types import Message

from bot import app
from config import Config
from utils.helpers import parse_tg_url

P = Config.CMD_PREFIX
MAX_FORWARD = 200  # Keep forwarding batches bounded and match the documented limit.

async def _wait_with_backoff(wait_time: int) -> None:
    """
    Espera automática con backoff en caso de flood wait.
    Muestra cuenta regresiva para que el usuario sepa.
    """
    if wait_time > 60:
        wait_time = 60  # Máximo 60 segundos
    
    print(f"Flood wait detected: waiting {wait_time} segundos...")
    
    # Cuenta regresiva cada 5 segundos
    for remaining in range(wait_time, 0, -5):
        print(f"Resuming in {remaining} segundos...")
        await asyncio.sleep(min(5, remaining))
        if remaining <= 5:
            await asyncio.sleep(remaining)
            break
    else:
        await asyncio.sleep(wait_time)
    
    print("Resuming message forwarding...")


async def _forward_without_cite(client, chat_id: int, from_chat_id: int, msg_id: int) -> Tuple[bool, Optional[int]]:
    """
    Reenvía un mensaje sin citar la fuente.
    Retorna (éxito, tiempo_de_espera_si_hubo_flood)
    """
    try:
        # copy_message copia el contenido sin citar la fuente
        await client.copy_message(
            chat_id=chat_id,
            from_chat_id=from_chat_id,
            message_id=msg_id
        )
        return True, None
        
    except FloodWait as e:
        # Telegram pide esperar
        wait_time = e.value
        if wait_time > 60:
            wait_time = 60
        await _wait_with_backoff(wait_time)
        return False, wait_time
        
    except Exception as e:
        print(f"❌ Error forwarding message {msg_id}: {e}")
        return False, None


async def _forward_with_cite(client, chat_id: int, from_chat_id: int, msg_id: int) -> Tuple[bool, Optional[int]]:
    """
    Reenvía un mensaje INCLUYENDO la cita de la fuente.
    """
    try:
        # forward_messages mantiene la cita original
        await client.forward_messages(
            chat_id=chat_id,
            from_chat_id=from_chat_id,
            message_ids=msg_id
        )
        return True, None
        
    except FloodWait as e:
        wait_time = e.value
        if wait_time > 60:
            wait_time = 60
        await _wait_with_backoff(wait_time)
        return False, wait_time
        
    except Exception as e:
        print(f"❌ Error forwarding message {msg_id}: {e}")
        return False, None


def _format_progress(current: int, total: int, elapsed: float, success: int, failed: int) -> str:
    """Formatea la barra de progreso"""
    percent = (current / total) * 100
    bar_length = 15
    filled = int(bar_length * current // total)
    bar = "█" * filled + "░" * (bar_length - filled)
    
    eta = (elapsed / current) * (total - current) if current > 0 else 0
    
    return (
        f"**FORWARDING.**\n\n"
        f"`{bar}` **{percent:.1f}%**\n\n"
        f"**Progress:** `{current}` / `{total}`\n"
        f"**Time** `{int(elapsed)}s`\n"
        f"*ETA:** `{eta:.0f}s`\n"
        f"**Successful:** `{success}` | **Failed:** `{failed}`\n"

    )


# ══════════════════════════════════════════════════════════════════════════════
# COMANDO .ren (sin cita)
# ══════════════════════════════════════════════════════════════════════════════

@app.on_message(filters.me & filters.command("ren", prefixes=P))
async def cmd_rename_forward(client, msg: Message):
    """
    Reenvía mensajes SIN citar la fuente original.
    Uso: .ren https://t.me/canal/1 20
    """
    await msg.delete()
    
    dest_chat = msg.chat.id
    args = msg.text.split()
    
    # Verificar argumentos
    if len(args) < 2:
        error_msg = await client.send_message(
            dest_chat,
            f"**How to use:**\n\n"
            f"**NOTE: Messages are forwarded WITHOUT citing the original source**\n"
            f"• `{P}ren https://t.me/canal/1 20` (forwards messages 1 through 20)\n"
            f"• `{P}ren https://t.me/canal/42` (forwards only message 42)\n"
            f"Maximum messages to forward: {MAX_FORWARD}"
        )
        await asyncio.sleep(8)
        await error_msg.delete()
        return
    
    # Parsear URL y argumentos
    url = args[1]
    try:
        info = parse_tg_url(url)
    except Exception as e:
        error_msg = await client.send_message(dest_chat, f"❌ **Invalid URL:** `{e}`")
        await asyncio.sleep(6)
        await error_msg.delete()
        return
    
    start_id = info["msg_id"]
    from_chat = info["chat_id"]
    
    # Determinar mensaje final
    if len(args) >= 3:
        try:
            end_id = int(args[2])
        except ValueError:
            error_msg = await client.send_message(dest_chat, f"❌ **end_id must be a number**")
            await asyncio.sleep(6)
            await error_msg.delete()
            return
    else:
        end_id = start_id
    
    # Validar rango
    if end_id < start_id:
        error_msg = await client.send_message(dest_chat, "❌ **end_id must be greater than or equal to the starting ID**")
        await asyncio.sleep(6)
        await error_msg.delete()
        return
    
    total = min(end_id - start_id + 1, MAX_FORWARD)
    
    if total <= 0:
        error_msg = await client.send_message(dest_chat, "❌ **There are no messages in that range**")
        await asyncio.sleep(6)
        await error_msg.delete()
        return
    
    # Mensaje de inicio
    status_msg = await client.send_message(
        dest_chat,
        f"**Starting forwarding (without source attribution)**\n\n"
        f"**Messages:** `{total}`\n"
        f"**Source:** `{from_chat}`\n"
        f"**Range:** `{start_id}` → `{start_id + total - 1}`"
    )
    
    # Variables de progreso
    success = 0
    failed = 0
    start_time = time.time()
    last_status_update = time.time()
    consecutive_floods = 0
    
    # Reenviar mensajes uno por uno
    for i, msg_id in enumerate(range(start_id, start_id + total), 1):
        # Intentar reenviar
        success_flag, wait_time = await _forward_without_cite(
            client, dest_chat, from_chat, msg_id
        )
        
        if success_flag:
            success += 1
            consecutive_floods = 0  # Resetear contador de floods
        else:
            failed += 1
            if wait_time:
                consecutive_floods += 1
                # Si hay muchos floods seguidos, esperar más tiempo
                if consecutive_floods >= 3:
                    extra_wait = random.randint(15, 30)
                    print(f"Multiple flood waits detected; extra pause of {extra_wait}s")
                    await asyncio.sleep(extra_wait)
        
        # Actualizar progreso cada segundos o al completar
        now = time.time()
        if now - last_status_update >= 10 or i == total:
            try:
                elapsed = now - start_time
                await status_msg.edit(
                    _format_progress(i, total, elapsed, success, failed)
                )
                last_status_update = now
            except Exception:
                pass
        
        # Pequeña pausa entre mensajes (evitar flood)
        await asyncio.sleep(2)
    
    # Mensaje final
    elapsed = int(time.time() - start_time)
    minutes, seconds = divmod(elapsed, 60)
    
    final_text = (
        f"**Forwarding completed (without source attribution)**\n\n"
        f"**Total:** `{total}`\n"
        f"**Successful:** `{success}`\n"
        f"**Failed:** `{failed}`\n"
        f"**Total time:** `{minutes}m {seconds:02d}s`\n\n"
    )
    
    await status_msg.edit(final_text)
    
    # Eliminar mensaje de progreso después de 15 segundos
    await asyncio.sleep(15)
    await status_msg.delete()


# ══════════════════════════════════════════════════════════════════════════════
# COMANDO .renfull (CON cita)
# ══════════════════════════════════════════════════════════════════════════════

@app.on_message(filters.me & filters.command("renfull", prefixes=P))
async def cmd_forward_with_cite(client, msg: Message):
    """
    Reenvía mensajes INCLUYENDO la cita de la fuente original.
    Uso: .renfull https://t.me/canal/1 20
    """
    await msg.delete()
    
    dest_chat = msg.chat.id
    args = msg.text.split()
    
    if len(args) < 2:
        error_msg = await client.send_message(
            dest_chat,
            f"**NOTE: This command INCLUDES attribution to the original channel**\n\n"
            f"*Usage:** `{P}renfull https://t.me/canal/1 20`\n"
            f"Maximum messages to forward: {MAX_FORWARD}"
        )
        await asyncio.sleep(8)
        await error_msg.delete()
        return
    
    # Parsear URL
    url = args[1]
    try:
        info = parse_tg_url(url)
    except Exception as e:
        error_msg = await client.send_message(dest_chat, f"❌ **Invalid URL:** `{e}`")
        await asyncio.sleep(6)
        await error_msg.delete()
        return
    
    start_id = info["msg_id"]
    from_chat = info["chat_id"]
    
    # Determinar end_id
    if len(args) >= 3:
        try:
            end_id = int(args[2])
        except ValueError:
            error_msg = await client.send_message(dest_chat, f"❌ **end_id must be a number**")
            await asyncio.sleep(6)
            await error_msg.delete()
            return
    else:
        end_id = start_id
    
    if end_id < start_id:
        error_msg = await client.send_message(dest_chat, "❌ **end_id must be greater than or equal to the starting ID**")
        await asyncio.sleep(6)
        await error_msg.delete()
        return
    
    total = min(end_id - start_id + 1, MAX_FORWARD)
    
    status_msg = await client.send_message(
        dest_chat,
        f"**Starting forwarding**\n\n"
        f"**Messages:** `{total}`\n"
        f"**Source:** `{from_chat}`"
    )
    
    success = 0
    failed = 0
    start_time = time.time()
    
    for i, msg_id in enumerate(range(start_id, start_id + total), 1):
        success_flag, _ = await _forward_with_cite(
            client, dest_chat, from_chat, msg_id
        )
        
        if success_flag:
            success += 1
        else:
            failed += 1
        
        # Actualizar progreso cada 5 mensajes
        if i % 10 == 0 or i == total:
            elapsed = int(time.time() - start_time)
            await status_msg.edit(
                f"**Progress:** `{i}/{total}`\n"
                f"Time: `{elapsed}s`\n"
                f"Successful: `{success}` | Fallos: `{failed}`\n"

            )
        
        await asyncio.sleep(2)
    
    elapsed = int(time.time() - start_time)
    minutes, seconds = divmod(elapsed, 60)
    
    final_text = (
        f"**Forwarding completed (WITH source attribution)**\n\n"
        f"**Successful:** `{success}`\n"
        f"**Failed:** `{failed}`\n"
        f"**Time:** `{minutes}m {seconds:02d}s`"
    )
    
    await status_msg.edit(final_text)
    await asyncio.sleep(15)
    await status_msg.delete()

