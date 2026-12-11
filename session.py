import asyncio

from pyrogram import Client
from config import Config


async def main():
    if not Config.API_ID or not Config.API_HASH:
        raise SystemExit("Set API_ID and API_HASH in your .env file first.")

    async with Client("my_session", api_id=Config.API_ID, api_hash=Config.API_HASH) as app:
        session_string = await app.export_session_string()
        print("\nSESSION_STRING (keep it private):")
        print(session_string)
        with open("session_string.txt", "w", encoding="utf-8") as f:
            f.write(session_string)
        print("\nSaved to session_string.txt. Do not upload or share this file.")


if __name__ == "__main__":
    asyncio.run(main())
