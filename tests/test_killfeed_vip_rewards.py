import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import pytest

import hll_API_backend as backend_module
from cogs import broadcast_killfeed as module
from cogs.broadcast_killfeed import BroadcastKillfeed, RollingFeed
from hll_API_backend import BifrostBackendClient, HLLBackendError


NOW = datetime(2026, 12, 6, tzinfo=timezone.utc).timestamp()
DEADLINE = datetime(2027, 3, 6, tzinfo=timezone.utc).timestamp()


def winning_feed():
    feed = RollingFeed()
    feed.award = {"kills": 1}
    feed.ingest([], NOW - 1)
    feed.ingest([
        {"action": "MATCH START", "timestamp_ms": NOW * 1000},
        {"timestamp_ms": NOW * 1000, "data": {
            "message": "KILL: Winner(Allies/76561198012345678) -> Enemy(Axis/456) with RIFLE"
        }},
    ], NOW)
    return feed


def test_vip_mutation_uses_platform_id_and_calendar_months(monkeypatch):
    monkeypatch.setattr(backend_module.time, "time", lambda: NOW)
    client = BifrostBackendClient({"bifrost": {"server_id": "test-server"}})
    client._graphql = AsyncMock(side_effect=[
        {"guildGetVips": {"success": True, "vips": []}},
        {"guildAddVip": {"success": True}},
    ])
    reward = winning_feed().vip_awards[0]
    assert reward["expires_at"] == DEADLINE
    asyncio.run(client.grant_vip_until(reward["player_id"], reward["player_name"], DEADLINE))
    query, variables = client._graphql.call_args.args
    assert "GuildAddVipInput!" in query
    assert variables == {"input": {
        "serverId": "test-server", "playerId": "76561198012345678",
        "playerName": "Winner", "vipDuration": 90,
    }}


def test_three_months_uses_calendar_months_at_month_end():
    stamp = datetime(2026, 11, 30, tzinfo=timezone.utc).timestamp()
    feed = RollingFeed()
    feed.award = {"kills": 1}
    feed.ingest([], stamp - 1)
    feed.ingest([
        {"action": "MATCH START", "timestamp_ms": stamp * 1000},
        {"action": "KILL", "timestamp_ms": stamp * 1000,
         "data": {"killer": "Winner", "killerId": "123", "victim": "Enemy"}},
    ], stamp)
    assert feed.vip_awards[0]["expires_at"] == datetime(2027, 2, 28, tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize("expiry", ["2027-06-01T00:00:00Z", None])
def test_longer_or_indefinite_existing_vip_is_preserved(monkeypatch, expiry):
    monkeypatch.setattr(backend_module.time, "time", lambda: NOW)
    client = BifrostBackendClient({"bifrost": {"server_id": "test-server"}})
    client._graphql = AsyncMock(return_value={"guildGetVips": {"success": True, "vips": [
        {"playerId": "123", "vipActive": True, "vipExpiresAt": expiry}
    ]}})
    asyncio.run(client.grant_vip_until("123", "Winner", DEADLINE))
    assert client._graphql.await_count == 1


def test_shorter_existing_vip_is_extended_and_retry_keeps_original_deadline(monkeypatch):
    monkeypatch.setattr(backend_module.time, "time", lambda: NOW + 86400)
    client = BifrostBackendClient({"bifrost": {"server_id": "test-server"}})
    client._graphql = AsyncMock(side_effect=[
        {"guildGetVips": {"success": True, "vips": [
            {"playerId": "123", "vipActive": True, "vipExpiresAt": "2027-01-01T00:00:00Z"}
        ]}},
        {"guildAddVip": {"success": True}},
    ])
    asyncio.run(client.grant_vip_until("123", "Winner", DEADLINE))
    assert client._graphql.call_args.args[1]["input"]["vipDuration"] == 89


@pytest.mark.parametrize("responses", [
    [{"guildGetVips": {"success": False, "error": "denied"}}],
    [{"guildGetVips": {"success": True}}],
    [{"guildGetVips": {"success": True, "vips": []}}, {"guildAddVip": {"success": False, "error": "denied"}}],
])
def test_vip_failures_are_not_reported_as_success(monkeypatch, responses):
    monkeypatch.setattr(backend_module.time, "time", lambda: NOW)
    client = BifrostBackendClient({"bifrost": {"server_id": "test-server"}})
    client._graphql = AsyncMock(side_effect=responses)
    with pytest.raises(HLLBackendError):
        asyncio.run(client.grant_vip_until("123", "Winner", DEADLINE))


def test_reward_saved_retried_after_restart_and_not_repeated(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "settings.json")
    clock = [NOW]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    client = Mock(provider="bifrost", grant_vip_until=AsyncMock(side_effect=HLLBackendError("limited", retry_after=10)))
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        cog = BroadcastKillfeed(Mock())
        feed = winning_feed()
        cog._save_new_vip_awards("hllv", feed)
        assert not feed.vip_awards
        assert len(cog.vip_awards) == 1
        await cog._grant_pending_vip("hllv", client)
        assert "limited" in cog._status_text("hllv")
        await cog._grant_pending_vip("hllv", client)
        assert client.grant_vip_until.await_count == 1
        clock[0] += 10
        client.grant_vip_until.side_effect = None
        await cog._grant_pending_vip("hllv", client)
        client.grant_vip_until.assert_awaited_with("76561198012345678", "Winner", DEADLINE)
        restarted = BroadcastKillfeed(Mock())
        assert all(reward["done"] for reward in restarted.vip_awards.values())
        restarted._save_new_vip_awards("hllv", winning_feed())
        await restarted._grant_pending_vip("hllv", client)
        assert client.grant_vip_until.await_count == 2
        # A still-pending reward also survives a restart and a new match.
        next_feed = winning_feed()
        next_feed.vip_awards[0]["match_started"] += 100
        next_feed.start_match(NOW + 200)
        restarted._save_new_vip_awards("hllv", next_feed)
        pending = BroadcastKillfeed(Mock())
        await pending._display_tick("hllv")  # Process earned rewards even with feed disabled.
        assert client.grant_vip_until.await_count == 3
        assert all(reward["done"] for reward in pending.vip_awards.values())
    asyncio.run(run())


def test_missing_platform_id_does_not_guess_from_name(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "settings.json")
    cog = BroadcastKillfeed(Mock())
    feed = winning_feed()
    feed.vip_awards[0]["player_id"] = ""
    cog._save_new_vip_awards("server_2", feed)
    client = Mock(grant_vip_until=AsyncMock())
    asyncio.run(cog._grant_pending_vip("server_2", client))
    client.grant_vip_until.assert_not_awaited()
    assert "platform ID is missing" in cog._status_text("server_2")


def test_failed_winner_does_not_block_later_rewards(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "settings.json")
    cog = BroadcastKillfeed(Mock())
    feed = winning_feed()
    missing_id = {**feed.vip_awards[0], "player_id": "", "match_started": NOW - 100}
    feed.vip_awards.appendleft(missing_id)
    cog._save_new_vip_awards("server_2", feed)
    client = Mock(grant_vip_until=AsyncMock())

    async def run():
        await cog._grant_pending_vip("server_2", client)
        client.grant_vip_until.assert_not_awaited()
        await cog._grant_pending_vip("server_2", client)
        client.grant_vip_until.assert_awaited_once_with("76561198012345678", "Winner", DEADLINE)
    asyncio.run(run())


def test_vip_grant_runs_even_if_broadcast_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(module.time, "time", lambda: NOW)
    client = Mock(provider="bifrost", grant_vip_until=AsyncMock(),
                  send_mapvote_message_to_all=AsyncMock(return_value={"playersNotified": 1}),
                  send_server_broadcast=AsyncMock(side_effect=HLLBackendError("broadcast down")))
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)
    cog = BroadcastKillfeed(Mock())
    cog.enabled.add("server_2")
    cog.feeds["server_2"] = winning_feed()
    with pytest.raises(HLLBackendError, match="broadcast down"):
        asyncio.run(cog._display_tick("server_2"))
    client.grant_vip_until.assert_awaited_once_with("76561198012345678", "Winner", DEADLINE)
    assert all(reward["done"] for reward in cog.vip_awards.values())


def test_failed_reward_storage_prevents_api_call_and_preserves_queue(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "settings.json")
    cog = BroadcastKillfeed(Mock())
    feed = winning_feed()
    monkeypatch.setattr(module, "atomic_json_dump", Mock(side_effect=OSError("disk full")))
    cog._save_new_vip_awards("server_2", feed)
    assert len(feed.vip_awards) == 1
    assert not cog.vip_awards
    assert "disk full" in cog._status_text("server_2")


def test_corrupt_reward_storage_is_not_overwritten(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "settings.json")
    ledger = tmp_path / "broadcast_killfeed_vip_awards.json"
    ledger.write_text("broken")
    cog = BroadcastKillfeed(Mock())
    feed = winning_feed()
    cog._save_new_vip_awards("server_2", feed)
    assert feed.vip_awards
    assert ledger.read_text() == "broken"
    assert "VIP reward storage error" in cog._status_text("server_2")
