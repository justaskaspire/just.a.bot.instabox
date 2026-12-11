from bot import app
from plugins.hello import *  # noqa: F401,F403 - imports register message handlers
from config import Config


if __name__ == "__main__":
    if not Config.API_ID or not Config.API_HASH or not Config.SESSION_STRING:
        raise SystemExit(
            "Missing Telegram credentials. Set API_ID, API_HASH and SESSION_STRING "
            "in the InstaBox environment variables."
        )

    print("Starting JustaBot; waiting for Telegram connection...", flush=True)
    app.run()
    print("JustaBot stopped.", flush=True)
