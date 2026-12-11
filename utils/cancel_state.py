"""Cancellation state shared by media operations."""
from typing import Dict

_cancel_state: Dict[int, dict] = {}


def start_phase(user_id: int, phase: str):
    """Start a phase without losing a cancellation requested just beforehand."""
    state = _cancel_state.setdefault(user_id, {"cancelled": False, "phase": None})
    state["phase"] = phase


def set_phase(user_id: int, phase: str):
    if user_id in _cancel_state:
        _cancel_state[user_id]["phase"] = phase


def request_cancel(user_id: int, create: bool = False) -> bool:
    """Mark an existing operation cancelled; create state only for a known active queue job."""
    if user_id not in _cancel_state:
        if not create:
            return False
        _cancel_state[user_id] = {"cancelled": False, "phase": None}
    _cancel_state[user_id]["cancelled"] = True
    return True


def is_cancelled(user_id: int) -> bool:
    return _cancel_state.get(user_id, {}).get("cancelled", False)


def get_phase(user_id: int) -> str:
    return _cancel_state.get(user_id, {}).get("phase")


def clear(user_id: int):
    _cancel_state.pop(user_id, None)


class OperationCancelled(Exception):
    pass
