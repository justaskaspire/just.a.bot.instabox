"""utils/progress.py — Progress bar helpers for download/upload."""
import time
import logging
import psutil
from utils.cancel_state import is_cancelled, OperationCancelled   

FILLED = "█"
EMPTY  = "░"
BAR_W  = 10


# ── Formatters ────────────────────────────────────────────────────────────────

def fmt_bytes(n: float) -> str:
    if n < 1024:
        return f"{n:.0f} B"
    n /= 1024
    if n < 1024:
        return f"{n:.1f} KB"
    n /= 1024
    if n < 1024:
        return f"{n:.2f} MB"
    n /= 1024
    if n < 1024:
        return f"{n:.2f} GB"
    n /= 1024
    return f"{n:.2f} TB"

def fmt_speed(bps: float) -> str:
    if bps <= 0:
        return "calculating..."
    if bps >= 1024 ** 2:
        return f"{bps / 1024**2:.2f} MB/s"
    if bps >= 1024:
        return f"{bps / 1024:.1f} KB/s"
    return f"{bps:.0f} B/s"


def fmt_eta(secs: float) -> str:
    s = max(0, int(secs))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {(s % 3600) // 60:02d}m"


def make_bar(pct: float) -> str:
    filled = round(pct / 100 * BAR_W)
    return FILLED * filled + EMPTY * (BAR_W - filled)


# ── Text builders ─────────────────────────────────────────────────────────────

def dl_text(current: int, total: int, start_time: float,
            op: str = "Downloading",
            fname: str = "") -> str:    
    pct     = (current / total * 100) if total else 0
    elapsed = max(time.time() - start_time, 0.01)
    speed   = current / elapsed
    eta     = (total - current) / speed if speed > 0 else 0
    bar     = make_bar(pct)
    total_s = fmt_bytes(total) if total else "?"
    name_line = f"**{fname}**\n" if fname else ""


    cpu  = psutil.cpu_percent(interval=None)
    ram  = psutil.virtual_memory()
    disk = psutil.disk_usage("/")

    return (
        f"{name_line}"
        f"{bar} **{pct:.1f}%**\n"
        f"status: #{op}\n"
        f"Size: {fmt_bytes(current)} / {total_s}\n"
        f"speed: {fmt_speed(speed)} - (ETA: ~ {fmt_eta(eta)})\n"
        f"`.cancel`\n\n"
        f"<blockquote>CPU: {cpu:.1f}% | "
        f"FREE {fmt_bytes(disk.free)} | "
        f"RAM {ram.percent:.1f}%</blockquote>"
    )

def ul_text(current: int, total: int, start_time: float) -> str:
    return dl_text(current, total, start_time, op="Upload")


async def safe_edit(message, text: str, **kwargs) -> bool:
    """Edit a Telegram status message without letting duplicate edits stop a job."""
    current = getattr(message, "text", None) or getattr(message, "caption", None)
    if current == text:
        return False
    try:
        await message.edit(text, **kwargs)
        return True
    except Exception as exc:
        error_name = type(exc).__name__.lower()
        error_text = str(exc).lower()
        if "messagenotmodified" in error_name or "message_not_modified" in error_text or "message is not modified" in error_text:
            return False
        logging.warning("Could not update Telegram progress message: %s", exc)
        return False


# ── Pyrogram progress callback ────────────────────────────────────────────────

async def progress_cb(current: int, total: int,
                      status_msg, t0: float, last_edit: list,
                      op: str = "Download",
                      fname: str = "",
                      user_id: int = 0 ) -> None:
    # Cancelled 
    if user_id and is_cancelled(user_id):
        raise OperationCancelled("progress cancelled")
     
    now = time.time()
    if current < total and (now - last_edit[0]) < 7.0:
        return
    last_edit[0] = now
    try:
        await safe_edit(status_msg, dl_text(current, total, t0, op, fname))
    except Exception:
        pass
