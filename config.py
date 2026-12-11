import os
import math
from dotenv import load_dotenv

load_dotenv()


def _int_env(name: str, default: str) -> int:
    raw = os.environ.get(name, default).strip()
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid {name}: expected an integer, got {raw!r}.") from exc


def _float_env(name: str, default: str) -> float:
    raw = os.environ.get(name, default).strip()
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid {name}: expected a number, got {raw!r}.") from exc
    if not math.isfinite(value):
        raise ValueError(f"Invalid {name}: value must be finite.")
    return value


class Config:
    API_ID = _int_env("API_ID", "0")
    API_HASH = os.environ.get("API_HASH", "").strip()
    SESSION_STRING = os.environ.get("SESSION_STRING", "").strip()

    CMD_PREFIX = os.environ.get("CMD_PREFIX", ".")
    if not CMD_PREFIX.strip():
        raise ValueError("Invalid CMD_PREFIX: it must not be empty.")

    MAX_DL_SIZE_GB = _float_env("MAX_DL_SIZE_GB", "4")
    if MAX_DL_SIZE_GB <= 0:
        raise ValueError("Invalid MAX_DL_SIZE_GB: it must be greater than zero.")
    MAX_DL_BYTES = int(MAX_DL_SIZE_GB * 1024 ** 3)

    AUTO_COPY_SOURCE_CHAT_IDS = [
        _int_env_value
        for _int_env_value in (
            _parse_chat_id(value)
            for value in os.environ.get("AUTO_COPY_SOURCE_CHAT_IDS", "").split(",")
            if value.strip()
        )
    ]
    AUTO_COPY_DEST_CHAT_ID = _int_env("AUTO_COPY_DEST_CHAT_ID", "0")

    GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
    GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()


def _parse_chat_id(value: str) -> int:
    raw = value.strip()
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(
            f"Invalid AUTO_COPY_SOURCE_CHAT_IDS entry {raw!r}: expected an integer chat ID."
        ) from exc
