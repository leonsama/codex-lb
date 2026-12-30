"""Run only inside a disposable, isolated Docker bridge. No public peer traffic."""

import asyncio
import secrets
import socket
from ipaddress import IPv4Address

from app.modules.proxy.live_turn import TurnConfig, launch


async def main():
    local = IPv4Address(socket.gethostbyname(socket.gethostname()))
    assert local.is_private and not local.is_loopback
    # The TURN utility loops its two allocations through this isolated container.
    # A self peer is intentionally forbidden by the production config validator.
    cfg = TurnConfig.model_construct(bind_ip=local, public_ip=local, peers=[local], first_port=41000, last_port=41009)
    password = secrets.token_hex(12)
    turn = await launch(cfg, 41000, "test", password)
    try:
        client = await asyncio.create_subprocess_exec(
            "turnutils_uclient",
            "-y",
            "-c",
            "-n",
            "4",
            "-u",
            "test",
            "-w",
            password,
            "-p",
            "41000",
            str(local),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await asyncio.wait_for(client.communicate(), 20)
        if client.returncode or b"tot_recv_msgs=8" not in output.replace(b" ", b""):
            raise RuntimeError(output.decode(errors="replace").replace(password, "[redacted]")[-800:])
        print("Authenticated coturn allocation pair exchanged eight packets")
    finally:
        await turn.stop()
    assert turn.process.returncode is not None


asyncio.run(main())
