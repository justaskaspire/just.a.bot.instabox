import os
from dotenv import load_dotenv

load_dotenv() # archivo .env

class Config:
    API_ID         = int(os.environ.get("API_ID", "0"))
    API_HASH       = os.environ.get("API_HASH", "")
    SESSION_STRING = os.environ.get("SESSION_STRING", "")
    CMD_PREFIX     = os.environ.get("CMD_PREFIX", ".")
    # opcional 
    MAX_DL_SIZE_GB = float(os.environ.get("MAX_DL_SIZE_GB", "4"))
    MAX_DL_BYTES   = int(MAX_DL_SIZE_GB * 1024 ** 3)

    # Optional automatic media-copy configuration (comma-separated chat IDs).
    AUTO_COPY_SOURCE_CHAT_IDS = [
        int(value.strip())
        for value in os.environ.get("AUTO_COPY_SOURCE_CHAT_IDS", "").split(",")
        if value.strip()
    ]
    AUTO_COPY_DEST_CHAT_ID = int(os.environ.get("AUTO_COPY_DEST_CHAT_ID", "0"))

    # Optional Google Gemini API configuration for the .ai command.
    GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
    GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
