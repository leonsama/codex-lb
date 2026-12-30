from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.clients.proxy import CodexControlResponse
from app.modules.proxy import live_relay as live
from app.modules.proxy.service import ProxyService


@pytest.mark.asyncio
async def test_reservation_and_fail_closed_calls(async_client, app_instance, monkeypatch):
    base = "/backend-api/codex/realtime/"
    auth = await async_client.post("/api/api-keys/", json={"name": "live-test"})
    headers = {"Authorization": "Bearer " + auth.json()["key"]}
    assert (await async_client.post(base + "relay", headers=headers)).status_code == 404
    cfg = live.TurnConfig.model_validate(
        dict(bind_ip="127.0.0.1", public_ip="192.0.2.8", peers=["8.8.8.8"], first_port=41000, last_port=41019)
    )
    relay = live.Relay(cfg)
    monkeypatch.setattr(app_instance.state, "live_relay", relay, raising=False)
    monkeypatch.setattr(live, "snapshot", AsyncMock(return_value={"mine": live.Remaining(22, True)}))
    turn = SimpleNamespace(port=41000, process=SimpleNamespace(returncode=None), stop=AsyncMock())
    monkeypatch.setattr(live, "launch", AsyncMock(return_value=turn))
    monkeypatch.setattr(live, "overloaded", lambda: False)
    try:
        assert (await async_client.post(base + "relay")).status_code == 401
        assert (await async_client.post(base + "calls", headers=headers)).status_code == 403

        async def upstream(_self, path, **kw):
            assert path == "realtime/calls"
            assert "x-live-lease" not in kw["headers"]
            assert kw["api_key"].assigned_account_ids == ["mine"]
            result = CodexControlResponse(201, b"answer", {"Location": "/v1/realtime/calls/rtc_test"})
            assert await kw["success_gate"]("mine", result)
            return result

        monkeypatch.setattr(ProxyService, "codex_control_request", upstream)
        monkeypatch.setattr(ProxyService, "bind_realtime_call_owner", AsyncMock(return_value="rtc_test"))
        fresh = await async_client.post(base + "relay", headers=headers)
        handle = fresh.json()["lease"]
        calls = await async_client.post(
            base + "calls",
            headers={**headers, "X-Live-Lease": handle, "Content-Type": "application/sdp"},
            content=b"v=0\r\na=candidate:1 1 udp 5 192.0.2.8 41001 typ relay\r\n",
        )
        assert calls.status_code == 201
        assert relay.leases[handle].owner == "mine"
        await relay.release(relay.leases[handle])
        turn.stop.reset_mock()
        offer = await async_client.post(base + "relay", headers=headers)
        assert offer.status_code == 200
        assert offer.headers["cache-control"] == "no-store"
        assert offer.json()["iceTransportPolicy"] == "relay"
        headers["X-Live-Lease"] = offer.json()["lease"]
        headers["Content-Type"] = "application/sdp"
        invalid = await async_client.post(base + "calls", headers=headers, content=b"v=0")
        assert invalid.status_code == 400
        turn.stop.assert_awaited_once()
        assert (await async_client.post(base + "calls", headers=headers)).status_code == 403
        monkeypatch.setattr(live, "overloaded", lambda: True)
        assert (await async_client.post(base + "relay", headers=headers)).status_code == 503
    finally:
        await relay.shutdown()
