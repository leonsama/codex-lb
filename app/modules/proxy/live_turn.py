"""Single-worker, per-call coturn processes. No TURN secrets in argv or logs."""

from __future__ import annotations

import asyncio
import secrets
import socket
import sys
import tempfile
import time
from dataclasses import dataclass
from ipaddress import IPv4Address
from pathlib import Path

from pydantic import BaseModel, Field, model_validator


class TurnConfig(BaseModel, extra="forbid"):
    public_ip: IPv4Address
    bind_ip: IPv4Address
    peers: list[IPv4Address] = Field(min_length=1)
    first_port: int = Field(ge=1024, le=65526)
    last_port: int = Field(ge=1033, le=65535)

    @model_validator(mode="after")
    def validate_ranges(self) -> TurnConfig:
        if self.last_port - self.first_port < 9:
            raise ValueError("Need a listener and nine relay ports")
        if any(not ip.is_global or ip.is_multicast or ip in (self.public_ip, self.bind_ip) for ip in self.peers):
            raise ValueError("Explicit public media peer addresses required")
        return self


def overloaded() -> bool:
    # Also protect the container when host memory still looks healthy.
    if sys.platform != "linux":
        return True
    import os

    try:
        root = Path("/sys/fs/cgroup")
        limit_path, used_path = root / "memory.max", root / "memory.current"
        if not limit_path.exists():
            limit_path = root / "memory/memory.limit_in_bytes"
            used_path = root / "memory/memory.usage_in_bytes"
        limit = limit_path.read_text().strip()
        if limit != "max" and int(limit) - int(used_path.read_text()) < 80 * 1024**2:
            return True
        available = next(
            line for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemAvailable:")
        )
        return int(available.split()[1]) < 128 * 1024 or os.getloadavg()[0] > len(os.sched_getaffinity(0)) * 0.90
    except (OSError, ValueError, StopIteration, AttributeError):
        return True


@dataclass(slots=True)
class Turn:
    process: asyncio.subprocess.Process
    port: int
    directory: tempfile.TemporaryDirectory[str]

    async def stop(self) -> None:
        if self.process.returncode is None:
            try:
                self.process.kill()
            except ProcessLookupError:
                pass
        await self.process.wait()
        self.directory.cleanup()


async def launch(config: TurnConfig, port: int, username: str, password: str) -> Turn:
    folder = tempfile.TemporaryDirectory(prefix="live-", dir="/dev/shm")
    root = Path(folder.name)
    path = root / "turn.conf"
    lines = [
        "lt-cred-mech",
        "realm=codex-live",
        "fingerprint",
        "no-cli",
        "no-tls",
        "no-dtls",
        "no-tcp",
        "no-tcp-relay",
        "no-multicast-peers",
        "no-software-attribute",
        "relay-threads=0",
        "total-quota=8",
        "user-quota=8",
        "log-file=stdout",
        f"pidfile={root}/turn.pid",
        f"userdb={root}/db",
        f"user={username}:{password}",
        f"listening-ip={config.bind_ip}",
        f"relay-ip={config.bind_ip}",
        f"listening-port={port}",
        f"min-port={port + 1}",
        f"max-port={port + 9}",
        "denied-peer-ip=0.0.0.0-255.255.255.255",
        "denied-peer-ip=::-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
        *(f"allowed-peer-ip={addr}" for addr in config.peers),
    ]
    if config.public_ip != config.bind_ip:
        lines.append(f"external-ip={config.public_ip}/{config.bind_ip}")
    try:
        path.write_text("\n".join(lines) + "\n", encoding="ascii")
        proc = await asyncio.create_subprocess_exec(
            "turnserver", "-c", str(path), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
        )
    except BaseException:
        folder.cleanup()
        raise
    relay = Turn(proc, port, folder)
    try:
        # A matching Binding success verifies the UDP listener before releasing credentials.
        loop = asyncio.get_running_loop()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            request = bytes.fromhex("000100002112a442") + secrets.token_bytes(12)
            deadline = time.monotonic() + 4
            while proc.returncode is None and time.monotonic() < deadline:
                await loop.sock_sendto(sock, request, (str(config.bind_ip), port))
                try:
                    reply, addr = await asyncio.wait_for(loop.sock_recvfrom(sock, 1024), 0.15)
                except (TimeoutError, ConnectionRefusedError):
                    continue
                if addr == (str(config.bind_ip), port) and reply[:2] == b"\x01\x01" and reply[4:20] == request[4:]:
                    await asyncio.sleep(0.05)
                    if proc.returncode is None:
                        return relay
        raise RuntimeError("TURN unavailable")
    except BaseException:
        await relay.stop()
        raise
