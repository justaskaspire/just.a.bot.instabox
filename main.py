from bot import app
from plugins.hello import *
from pyrogram import filters
from config import Config


# TEMPORARY DIAGNOSTICS: remove after command dispatch is confirmed.
@app.on_message(filters.all, group=-100)
async def _diagnose_outgoing_commands(client, message):
    if not message.outgoing:
        return
    command_text = message.text or message.caption or ""
    if not Config.CMD_PREFIX or not command_text.startswith(Config.CMD_PREFIX):
        return
    me = await client.get_me()
    sender_id = message.from_user.id if message.from_user else None
    print(
        f"[DIAG] outgoing command update received; message_id={message.id}; "
        f"sender_id={sender_id}; account_id={me.id}; is_self={bool(message.from_user and message.from_user.is_self)}; "
        f"prefix={Config.CMD_PREFIX!r}; text={command_text[:120]!r}",
        flush=True,
    )

""" 
# Esta función reemplaza a la original de Pyrogram para que entienda los IDs nuevos.
def get_peer_type_new(peer_id: int) -> str:
    peer_id_str = str(peer_id)
    if not peer_id_str.startswith("-"):
        return "user"
    # Esta es la línea clave: ahora reconoce los IDs que empiezan con -1002 o -1001
    elif peer_id_str.startswith(("-1001", "-1002")):
        return "channel"
    elif peer_id_str.startswith("-100"):
        return "channel" # Para canales con el formato antiguo
    else:
        return "chat"
"""

if __name__ == "__main__":
    from config import Config

    if not Config.API_ID or not Config.API_HASH or not Config.SESSION_STRING:
        raise SystemExit(
            "Missing Telegram credentials. Set API_ID, API_HASH and SESSION_STRING in .env."
        )

    print("Userbot online :D")
    app.run()
    print("Userbot stopped by user :[")
