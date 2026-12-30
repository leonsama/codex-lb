"""Observed refresh failures, local to the single Live worker."""

import time

_failures: dict[str, float] = {}


def observe_refresh(account_id: str, *, succeeded: bool, written: bool) -> None:
    if not succeeded:
        _failures.setdefault(account_id, time.monotonic())
    elif written:
        _failures.pop(account_id, None)


def failure_since(account_id: str) -> float | None:
    return _failures.get(account_id)
