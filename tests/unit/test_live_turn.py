import asyncio
import time
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.usage.live_quota import observe_refresh
from app.db.models import UsageHistory
from app.modules.api_keys.service import ApiKeyData
from app.modules.proxy import live_relay as live


def row(minutes, used, age=0):
    now = int(time.time())
    return UsageHistory(
        window_minutes=minutes,
        used_percent=used,
        recorded_at=datetime.fromtimestamp(now - age, timezone.utc),
        reset_at=now + 2000,
    )


def test_live_thresholds_missing_windows_and_refresh():
    key = ApiKeyData(
        id="a",
        name="a",
        key_prefix="a",
        allowed_models=None,
        enforced_model=None,
        enforced_reasoning_effort=None,
        enforced_service_tier=None,
        expires_at=None,
        is_active=True,
        created_at=datetime.now(timezone.utc),
        last_used_at=None,
    )
    item = live.Lease("a", AsyncMock(), 0, owner="mine")
    for first, second in [(300, 10080), (10080, 300)]:

        def sample(used, age=0):
            by_duration = {first: row(first, used, age), second: row(second, 20)}
            return live.remaining(by_duration[300], by_duration[10080], time.time())

        assert sample(89.9).admit()
        assert not sample(90).admit()
        assert not sample(50, 100).admit()
        assert not item.should_stop(sample(94.9), 0)
        assert item.should_stop(sample(95), 0)
    available = live.Remaining(20, True)
    missing = live.Remaining(None, False)
    assert not item.should_stop(missing, 0)
    assert not item.should_stop(missing, 119)
    assert item.should_stop(missing, 120)
    assert not item.should_stop(available, 120)
    assert not item.should_stop(missing, 121)
    assert not item.should_stop(available, 240)
    assert not item.should_stop(missing, 241)
    assert item.should_stop(live.Remaining(4, False), 242)
    rows = {"mine": available, "other": available}
    scoped = replace(key, account_assignment_scope_enabled=True, assigned_account_ids=["mine"])
    assert live.eligible(scoped, rows).assigned_account_ids == ["mine"]
    observe_refresh("mine", succeeded=False, written=False)
    try:
        failed = live.failure_since("mine")
        observe_refresh("mine", succeeded=True, written=False)
        assert live.failure_since("mine") == failed
        assert live.eligible(scoped, rows) is None
        assert live.eligible(key, rows).assigned_account_ids == ["other"]
    finally:
        observe_refresh("mine", succeeded=True, written=True)


@pytest.mark.asyncio
async def test_only_matching_key_can_claim_once_and_stop_is_isolated():
    cfg = live.TurnConfig.model_validate(
        dict(bind_ip="127.0.0.1", public_ip="192.0.2.8", peers=["8.8.8.8"], first_port=41000, last_port=41019)
    )
    relay = live.Relay(cfg)
    a, b = [
        live.Lease(
            k,
            SimpleNamespace(port=41000, process=SimpleNamespace(returncode=None), stop=AsyncMock()),
            time.monotonic() + 60,
        )
        for k in ("a", "b")
    ]
    relay.leases.update(first=a, second=b)
    assert not relay.claim("first", SimpleNamespace(id="b"))
    assert relay.claim("first", SimpleNamespace(id="a")) is a
    assert not relay.claim("first", SimpleNamespace(id="a"))
    a.digest = "owned"
    assert relay.attach("owned") is a
    a.control = asyncio.create_task(asyncio.sleep(30))
    assert not relay.attach("owned")
    candidate = b"a=candidate:1 1 udp 5 192.0.2.8 41001 typ relay\r\n"
    assert live.relay_offer(candidate, "application/sdp", cfg, a)
    for wrong in (b"", candidate.replace(b"41001", b"41011"), candidate + candidate.replace(b"relay", b"host")):
        assert not live.relay_offer(wrong, "application/sdp", cfg, a)
    await relay.release(a)
    await asyncio.gather(a.control, return_exceptions=True)
    assert a.control.cancelled()
    a.turn.stop.assert_awaited_once()
    b.turn.stop.assert_not_awaited()
    await relay.shutdown()
    b.turn.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_monitor_cuts_all_and_only_affected_calls(monkeypatch):
    cfg = live.TurnConfig.model_validate(
        dict(bind_ip="127.0.0.1", public_ip="192.0.2.8", peers=["8.8.8.8"], first_port=41000, last_port=41039)
    )
    relay = live.Relay(cfg)
    sessions = []
    for index, owner in enumerate(("a", "b", "a")):
        turn = SimpleNamespace(process=SimpleNamespace(returncode=None), stop=AsyncMock())
        lease = live.Lease(
            "key", turn, time.monotonic() + 30, owner=owner, control=asyncio.create_task(asyncio.sleep(60))
        )
        sessions.append(lease)
        relay.leases[str(index)] = lease
    monkeypatch.setattr(
        live, "snapshot", AsyncMock(return_value={"a": live.Remaining(5, True), "b": live.Remaining(9, True)})
    )
    relay.monitor = asyncio.create_task(relay.watch())
    try:
        async with asyncio.timeout(5):
            while len(relay.leases) > 1:
                await asyncio.sleep(0.05)
        assert list(relay.leases) == ["1"]
        assert not sessions[1].control.done()
        for lease in (sessions[0], sessions[2]):
            lease.turn.stop.assert_awaited_once()
            assert lease.control.cancelled()
    finally:
        await relay.shutdown()
        await asyncio.gather(*(item.control for item in sessions), return_exceptions=True)
