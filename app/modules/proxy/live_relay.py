"""Opt-in Live relay admission and ownership for a single server process."""

from __future__ import annotations

import asyncio
import math
import secrets
import time
from dataclasses import dataclass, replace
from email.parser import BytesParser
from email.policy import default
from pathlib import Path

from app.core.usage.live_quota import failure_since
from app.core.usage.refresh_policy import USAGE_REFRESH_INTERVAL_SECONDS
from app.core.utils.time import naive_utc_to_epoch
from app.db.models import UsageHistory
from app.db.session import get_background_session
from app.modules.api_keys.service import ApiKeyData
from app.modules.proxy.live_turn import Turn, TurnConfig, launch, overloaded
from app.modules.usage.repository import UsageRepository


@dataclass(frozen=True, slots=True)
class Remaining:
    lowest: float | None
    complete: bool

    def admit(self) -> bool:
        return self.complete and self.lowest is not None and self.lowest > 10


def remaining(short: UsageHistory | None, week: UsageHistory | None, now: float) -> Remaining:
    values: list[float] = []
    for row, minutes in ((short, 300), (week, 10080)):
        if row is None or row.window_minutes != minutes or row.reset_at is None or row.reset_at <= now:
            continue
        age = now - naive_utc_to_epoch(row.response_received_at or row.recorded_at)
        if not 0 <= age <= USAGE_REFRESH_INTERVAL_SECONDS + 30:
            continue
        if math.isfinite(row.used_percent) and 0 <= row.used_percent <= 100:
            values.append(100 - row.used_percent)
    return Remaining(min(values, default=None), len(values) == 2)


async def snapshot() -> dict[str, Remaining]:
    async with asyncio.timeout(4), get_background_session() as db:
        repo = UsageRepository(db)
        short = await repo.latest_by_account("primary")
        week = await repo.latest_by_account("secondary")
    now = time.time()
    return {k: remaining(short.get(k), week.get(k), now) for k in short.keys() | week.keys()}


def eligible(key: ApiKeyData, rows: dict[str, Remaining]) -> ApiKeyData | None:
    ids = [
        k
        for k, v in rows.items()
        if v.admit()
        and failure_since(k) is None
        and (not key.account_assignment_scope_enabled or k in key.assigned_account_ids)
    ]
    return replace(key, account_assignment_scope_enabled=True, assigned_account_ids=ids) if ids else None


@dataclass(slots=True)
class Lease:
    key_id: str
    turn: Turn
    deadline: float
    claimed: bool = False
    digest: str | None = None
    owner: str | None = None
    control: asyncio.Task[None] | None = None
    missing_since: float | None = None

    def should_stop(self, reading: Remaining, now: float) -> bool:
        if reading.lowest is not None and reading.lowest <= 5:
            return True
        failed = failure_since(self.owner) if self.owner else None
        if reading.complete and failed is None:
            self.missing_since = None
            return False
        self.missing_since = min(
            now, failed if failed is not None else now, self.missing_since if self.missing_since is not None else now
        )
        return now - self.missing_since >= 120


@dataclass(frozen=True, slots=True)
class Reservation:
    lease: str
    urls: list[str]
    username: str
    credential: str


def relay_offer(body: bytes, content_type: str, config: TurnConfig, lease: Lease) -> bool:
    if len(body) > 256 * 1024 or "\r" in content_type or "\n" in content_type:
        return False
    if content_type.lower().startswith("multipart/form-data;"):
        message = BytesParser(policy=default).parsebytes(
            b"Content-Type: " + content_type.encode("ascii") + b"\r\n\r\n" + body
        )
        offers = [
            part.get_payload(decode=True)
            for part in message.walk()
            if part.get_param("name", header="content-disposition") == "sdp"
        ]
        if len(offers) != 1 or not isinstance(offers[0], bytes):
            return False
        body = offers[0]
    elif content_type.split(";")[0].strip().lower() != "application/sdp":
        return False
    seen = False
    for line in body.splitlines():
        if not line.lower().startswith(b"a=candidate:"):
            continue
        fields = line.split()
        if (
            len(fields) < 8
            or fields[2].lower() != b"udp"
            or fields[4] != str(config.public_ip).encode()
            or not fields[5].isdigit()
            or len(fields[5]) > 5
            or not lease.turn.port < int(fields[5]) <= lease.turn.port + 9
            or fields[6:8] != [b"typ", b"relay"]
        ):
            return False
        seen = True
    return seen


class Relay:
    def __init__(self, config: TurnConfig):
        self.config = config
        self.leases: dict[str, Lease] = {}
        self.lock = asyncio.Lock()
        self.monitor: asyncio.Task[None] | None = None
        self.cooldown = 0.0
        self.closing = False

    async def reserve(self, key: ApiKeyData) -> Reservation | None:
        if self.closing or self.lock.locked() or time.monotonic() < self.cooldown:
            return None
        async with self.lock:
            if self.closing or overloaded():
                self.cooldown = time.monotonic() + 15
                return None
            cfg = self.config
            if any(entry.key_id == key.id and entry.owner is None for entry in self.leases.values()):
                return None
            used = {entry.turn.port for entry in self.leases.values()}
            port = next((p for p in range(cfg.first_port, cfg.last_port - 8, 10) if p not in used), None)
            if port is None or eligible(key, await snapshot()) is None:
                return None
            handle = secrets.token_urlsafe(24)
            username = secrets.token_hex(16)
            password = secrets.token_hex(24)
            startup = asyncio.create_task(launch(cfg, port, username, password))
            try:
                turn = await asyncio.shield(startup)
            except asyncio.CancelledError:
                # The child may already exist while asyncio is creating its transport.
                # Finish startup so the child can be explicitly reaped.
                result = await asyncio.gather(startup, return_exceptions=True)
                if isinstance(result[0], Turn):
                    await result[0].stop()
                raise
            self.leases[handle] = Lease(key.id, turn, time.monotonic() + 45)
            if self.monitor is None or self.monitor.done():
                self.monitor = asyncio.create_task(self.watch())
            return Reservation(handle, [f"turn:{cfg.public_ip}:{port}?transport=udp"], username, password)

    def claim(self, handle: str, key: ApiKeyData) -> Lease | None:
        item = self.leases.get(handle)
        if (
            item is None
            or item.claimed
            or item.key_id != key.id
            or item.deadline <= time.monotonic()
            or item.turn.process.returncode is not None
            or self.closing
        ):
            return None
        item.claimed = True
        return item

    def attach(self, digest: str) -> Lease | None:
        for item in self.leases.values():
            if (
                item.digest == digest
                and item.control is None
                and item.deadline > time.monotonic()
                and item.turn.process.returncode is None
            ):
                return item
        return None

    async def release(self, item: Lease) -> None:
        handle = next((k for k, v in self.leases.items() if v is item), None)
        if handle is None:
            return
        del self.leases[handle]
        if item.control and not item.control.done():
            item.control.cancel()
        await item.turn.stop()

    async def watch(self) -> None:
        try:
            while self.leases and not self.closing:
                await asyncio.sleep(1)
                now = time.monotonic()
                for item in list(self.leases.values()):
                    if item.turn.process.returncode is not None or (item.control is None and item.deadline <= now):
                        await self.release(item)
                active = [i for i in self.leases.values() if i.owner]
                if not active:
                    continue
                try:
                    rows = await snapshot()
                except Exception:
                    rows = {}
                for item in active:
                    if item.should_stop(rows.get(item.owner or "", Remaining(None, False)), time.monotonic()):
                        await self.release(item)
        finally:
            for item in list(self.leases.values()):
                await self.release(item)

    async def shutdown(self) -> None:
        self.closing = True
        async with self.lock:
            if self.monitor is not None:
                await self.monitor
            for item in list(self.leases.values()):
                await self.release(item)


def create_relay(path: Path | None) -> Relay | None:
    return Relay(TurnConfig.model_validate_json(path.read_bytes())) if path is not None else None
