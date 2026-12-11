"""Single-worker FIFO queue for resource-heavy media commands."""
import asyncio
import itertools
from collections import deque
from functools import wraps
from pyrogram import filters
from pyrogram.types import Message
from bot import app
from config import Config
from utils.cancel_state import request_cancel, clear

P = Config.CMD_PREFIX
_MAX_PENDING = 10
_ids = itertools.count(1)
_pending = deque()
_history = deque(maxlen=20)
_worker_task = None
_worker_lock = asyncio.Lock()
_paused = False
_resume_event = asyncio.Event()
_resume_event.set()
_active = None


async def _worker():
    global _active, _worker_task
    while True:
        await _resume_event.wait()
        if not _pending:
            return
        job = _pending.popleft()
        _active = job
        job["status"] = "running"
        _history.appendleft(job)
        try:
            await job["handler"](job["client"], job["message"])
            if job.get("cancel_requested"):
                job["status"] = "cancelled"
            elif job["status"] == "running":
                job["status"] = "finished"
        except Exception as exc:
            job["status"] = "failed"
            job["error"] = str(exc)[:160]
            print(f"[QUEUE] job {job['id']} failed: {exc}", flush=True)
        finally:
            clear(job["client"].me.id)
            _active = None


async def _ensure_worker():
    global _worker_task
    async with _worker_lock:
        if _worker_task is None or _worker_task.done():
            _worker_task = asyncio.create_task(_worker(), name="media-job-queue")


def queue_job(label):
    def decorate(handler):
        @wraps(handler)
        async def wrapped(client, msg: Message):
            if len(_pending) >= _MAX_PENDING:
                await msg.reply_text(f"Queue is full ({_MAX_PENDING} waiting jobs). Try again later.")
                return
            job = {"id": next(_ids), "label": label, "handler": handler,
                   "client": client, "message": msg, "status": "queued"}
            _pending.append(job)
            position = len(_pending) + (1 if _active else 0)
            await msg.reply_text(
                f"🕒 Added to processing queue\nJob: #{job['id']} — {label}\n"
                f"Position: {position}\nOnly one heavy job runs at a time. "
                f"Use {P}queue to check."
            )
            await _ensure_worker()
        return wrapped
    return decorate


def cancel_active_and_pause():
    """Request cancellation of only the active job and hold all waiting jobs."""
    global _paused
    if _active is None:
        return False
    _paused = True
    _resume_event.clear()
    _active["cancel_requested"] = True
    request_cancel(_active["client"].me.id, create=True)
    return True


def _format_jobs():
    rows = [f"⚙️ Running: #{_active['id']} — {_active['label']}" if _active
            else "⚙️ Running: none"]
    if _paused:
        rows.append("⏸ Queue paused")
    rows.append("Waiting:")
    rows.extend(f"⏸ #{j['id']} — {j['label']}" if _paused else f"🕒 #{j['id']} — {j['label']}" for j in _pending) if _pending else rows.append("none")
    recent = [j for j in _history if j is not _active]
    if recent:
        rows.append("Recent:")
        rows.extend(f"{'✅' if j['status'] == 'finished' else '❌' if j['status'] == 'failed' else '🛑' if j['status'] == 'cancelled' else '⏳'} "
                    f"#{j['id']} — {j['label']} ({j['status']})" for j in recent[:5])
    return "\n".join(rows)


@app.on_message(filters.me & filters.command(["queue", "jobs"], prefixes=P))
async def queue_status(_, msg: Message):
    await msg.edit("📋 Media job queue\n\n" + _format_jobs())


@app.on_message(filters.me & filters.command("pausequeue", prefixes=P))
async def pause_queue(_, msg: Message):
    global _paused
    _paused = True
    _resume_event.clear()
    await msg.edit("⏸ Queue paused. The current job will finish; waiting jobs will not start.")


@app.on_message(filters.me & filters.command(["startjobs", "resumequeue"], prefixes=P))
async def resume_queue(_, msg: Message):
    global _paused
    _paused = False
    _resume_event.set()
    await msg.edit("▶️ Queue resumed. Waiting jobs will continue in their original order.")
    await _ensure_worker()


@app.on_message(filters.me & filters.command("clearqueue", prefixes=P))
async def clear_queue(_, msg: Message):
    count = len(_pending)
    while _pending:
        job = _pending.popleft()
        job["status"] = "cancelled"
        _history.appendleft(job)
    await msg.edit(f"🧹 Removed {count} waiting job(s). The running job was not interrupted.")


@app.on_message(filters.me & filters.command("canceljob", prefixes=P))
async def cancel_queued_job(_, msg: Message):
    parts = (msg.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await msg.edit(f"Usage: {P}canceljob <job_id>")
        return
    job_id = int(parts[1])
    for job in list(_pending):
        if job["id"] == job_id:
            _pending.remove(job)
            job["status"] = "cancelled"
            _history.appendleft(job)
            await msg.edit(f"🛑 Cancelled queued job #{job_id}.")
            return
    await msg.edit("That job is not waiting. Use .cancel to stop the active operation.")
