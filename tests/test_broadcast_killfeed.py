import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from cogs import broadcast_killfeed as module
from cogs.broadcast_killfeed import BroadcastKillfeed, RollingFeed, format_kill
from hll_API_backend import BifrostBackendClient, HLLBackendError


def kill(stamp=1000, killer="SoldierOne", **extra):
    return {"action": "KILL", "timestamp_ms": stamp * 1000,
            "data": {"killer": killer, "victim": "EnemyPlayer", "weapon": "M1 GARAND"}, **extra}


def test_format_and_teamkill():
    assert format_kill(kill()) == "SoldierOne [M1 GARAND] EnemyPlayer"
    event = kill(action="TEAM KILL")
    event["data"] = json.dumps(event["data"])
    assert format_kill(event) == "[TK] SoldierOne [M1 GARAND] EnemyPlayer"
    assert format_kill({"action": "CHAT", "data": {}}) is None
    assert format_kill({"action": "KILL", "data": "broken"}) is None
    assert format_kill({"action": "KILL", "data": {"weapon": "Gun"}}) is None


def test_startup_deduplication_and_expiry():
    feed = RollingFeed()
    feed.ingest([kill()], 1000)
    assert feed.render(1000) == ""
    feed.ingest([kill(), kill(1001)], 1001)
    feed.ingest([kill(1001)], 1002)
    assert feed.render(1002).count("M1 GARAND") == 1
    assert feed.render(1046) == ""


def test_latest_five_distinct_kills_at_same_timestamp():
    feed = RollingFeed()
    feed.ingest([], 1000)
    feed.ingest([kill(killer=f"Player{i}") for i in range(9)], 1000)
    lines = feed.render(1000).splitlines()
    assert len(lines) == 5
    assert lines[0].startswith("Player8")
    assert lines[-1].startswith("Player4")


def test_old_logs_and_injected_newlines_are_not_shown():
    feed = RollingFeed()
    feed.ingest([], 1000)
    feed.ingest([kill(800), kill(killer="A\nB"), kill(1100)], 1000)
    assert feed.render(1000) == "A B [M1 GARAND] EnemyPlayer"


def test_banner_length_is_bounded():
    feed = RollingFeed()
    feed.ingest([], 1000)
    logs = [kill(killer="K" * 200 + str(i), action="TEAM KILL") for i in range(5)]
    for event in logs:
        event["data"].update(victim="V" * 200, weapon="W" * 200)
    feed.ingest(logs, 1000)
    assert len(feed.render(1000)) <= 500
    assert len(feed.render(1000).splitlines()) == 5


def backend():
    return BifrostBackendClient({"bifrost": {"server_id": "test-server"}})


def test_broadcast_mutation_clear_and_errors():
    async def run():
        client = backend()
        client._graphql = AsyncMock(return_value={"guildSendBroadcast": {"success": True}})
        await client.send_server_broadcast("  test  ")
        query, variables = client._graphql.call_args.args
        assert "guildSendBroadcast(input: $input)" in query
        assert variables == {"input": {"serverId": "test-server", "message": "test"}}
        await client.send_server_broadcast("")
        assert client._graphql.call_args.args[1]["input"]["message"] == ""
        with pytest.raises(HLLBackendError):
            await client.send_server_broadcast("x" * 501)
        client._graphql.return_value = {"guildSendBroadcast": {"success": False, "error": "denied"}}
        with pytest.raises(HLLBackendError, match="denied"):
            await client.send_server_broadcast("test")
    asyncio.run(run())


def test_concurrent_log_consumers_share_empty_cache():
    async def run():
        client = backend()
        client._graphql = AsyncMock(return_value={"guildGetLogs": {"success": True, "logs": []}})
        assert await asyncio.gather(client.get_mapvote_logs(), client.get_mapvote_logs()) == [[], []]
        assert client._graphql.await_count == 1
        client._logs_fetched_at -= 16
        await client.get_mapvote_logs()
        assert client._graphql.await_count == 2
    asyncio.run(run())


def test_failed_logs_do_not_prime_feed_or_cache():
    async def run():
        client = backend()
        client._graphql = AsyncMock(return_value={"guildGetLogs": {"success": False, "error": "down"}})
        with pytest.raises(HLLBackendError, match="down"):
            await client.get_mapvote_logs()
        assert client._logs_fetched_at is None
    asyncio.run(run())


def test_tick_updates_only_changes_then_clears(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))
    clock = [1000]
    monkeypatch.setattr(module.time, "time", lambda: clock[0])
    client = Mock(provider="bifrost", get_killfeed_logs=AsyncMock(return_value=[]),
                  send_server_broadcast=AsyncMock())
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        cog = BroadcastKillfeed(Mock())
        cog.enabled.add("server_2")
        await cog._tick("server_2")
        client.send_server_broadcast.assert_awaited_once_with("")
        client.get_killfeed_logs.return_value = [kill()]
        await cog._tick("server_2")
        await cog._tick("server_2")
        assert client.send_server_broadcast.await_count == 2
        clock[0] = 1046
        await cog._tick("server_2")
        assert client.send_server_broadcast.await_count == 3
        client.send_server_broadcast.assert_awaited_with("")
        cog.enabled.clear()
        await cog._tick("server_2")
        assert client.send_server_broadcast.await_count == 3
    asyncio.run(run())


def test_command_persists_and_off_clears(monkeypatch, tmp_path):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(module, "STATE_FILE", str(path))
    client = Mock(provider="bifrost", get_killfeed_logs=AsyncMock(return_value=[kill()]),
                  send_server_broadcast=AsyncMock())
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        interaction = Mock(response=Mock(defer=AsyncMock()), followup=Mock(send=AsyncMock()))
        cog = BroadcastKillfeed(Mock())
        assert not cog.enabled
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "on", "hllv")
        assert json.loads(path.read_text()) == {"server_2": False, "hllv": True}
        assert cog.feeds["hllv"].render(1000) == ""
        assert BroadcastKillfeed(Mock()).enabled == {"hllv"}
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "off", "hllv")
        client.send_server_broadcast.assert_awaited_once_with("")
        assert not BroadcastKillfeed(Mock()).enabled
    asyncio.run(run())


def test_test_banner_does_not_enable_feed_and_survives_next_poll(monkeypatch, tmp_path):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(module, "STATE_FILE", str(path))
    monkeypatch.setattr(module.time, "time", lambda: 1000)
    client = Mock(provider="bifrost", get_killfeed_logs=AsyncMock(return_value=[]),
                  send_server_broadcast=AsyncMock())
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        interaction = Mock(response=Mock(defer=AsyncMock()), followup=Mock(send=AsyncMock()))
        cog = BroadcastKillfeed(Mock())
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "test", "hllv")
        assert not cog.enabled
        assert not path.exists()
        message = client.send_server_broadcast.call_args.args[0]
        assert "KILL FEED TEST" in message and "[TK]" in message
        client.get_killfeed_logs.assert_not_awaited()
        cog.enabled.add("hllv")
        await cog._tick("hllv")
        client.send_server_broadcast.assert_awaited_once()
        assert cog.feeds["hllv"].render(1046) == ""
    asyncio.run(run())


def test_status_reports_poll_and_broadcast_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))

    async def run():
        interaction = Mock(response=Mock(defer=AsyncMock()), followup=Mock(send=AsyncMock()))
        cog = BroadcastKillfeed(Mock())
        cog.diagnostics["server_2"] = {
            "last_poll": 1000, "logs": 10, "recognised_kills": 3, "recent_kills": 0,
            "last_broadcast": 999, "banner_lines": 0, "error": "Server unreachable",
        }
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "status")
        text = interaction.followup.send.call_args.args[0]
        assert "recognised kills/TKs: 3" in text
        assert "last 45 seconds: 0" in text
        assert "Server unreachable" in text
        assert "Last accepted broadcast" in text
    asyncio.run(run())


def test_rejected_test_broadcast_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))
    client = Mock(provider="bifrost", send_server_broadcast=AsyncMock(side_effect=HLLBackendError("denied")))
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        interaction = Mock(response=Mock(defer=AsyncMock()), followup=Mock(send=AsyncMock()))
        cog = BroadcastKillfeed(Mock())
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "test")
        assert "denied" in interaction.followup.send.call_args.args[0]
        assert cog.diagnostics["server_2"]["error"] == "denied"
        assert not cog.enabled
    asyncio.run(run())


@pytest.mark.parametrize("action,prefix", [("KILL", ""), ("TEAM KILL", "[TK] "), ("TEAM_KILL", "[TK] ")])
def test_raw_rcon_kill_format(action, prefix):
    message = f"{action}: SoldierOne(Allies/76561198012345678) -> EnemyPlayer(Axis/76561198087654321) with M1 GARAND"
    assert format_kill({"data": {"message": message}}) == f"{prefix}SoldierOne [M1 GARAND] EnemyPlayer"
    assert format_kill({"data": {"message": "[1.5 sec (1785772800)] " + message}}) == f"{prefix}SoldierOne [M1 GARAND] EnemyPlayer"


def test_raw_chat_cannot_be_mistaken_for_kill():
    message = "CHAT[Team][Player]: KILL: SoldierOne(Allies/123) -> EnemyPlayer(Axis/456) with M1 GARAND"
    assert format_kill({"data": {"message": message}}) is None


def test_raw_logs_are_normalised_and_cached():
    async def run():
        client = backend()
        client._graphql = AsyncMock(return_value={"guildGetRawLogs": {"success": True, "logs": [
            {"timestamp": "2026-08-03T16:00:00Z", "message": "KILL: A(Allies/123) -> B(Axis/456) with RIFLE"},
        ]}})
        first, second = await asyncio.gather(client.get_killfeed_logs(), client.get_killfeed_logs())
        assert first == second
        assert first[0]["timestamp_ms"] == 1785772800000
        assert format_kill(first[0]) == "A [RIFLE] B"
        assert client._graphql.await_count == 1
        query, variables = client._graphql.call_args.args
        assert "guildGetRawLogs(serverId: $serverId)" in query
        assert variables == {"serverId": "test-server"}
        client._raw_logs_fetched_at -= 16
        await client.get_killfeed_logs()
        assert client._graphql.await_count == 2
    asyncio.run(run())


@pytest.mark.parametrize("payload", [
    {"success": False, "error": "unavailable"},
    {"success": True, "logs": None},
])
def test_invalid_raw_logs_raise_without_caching(payload):
    async def run():
        client = backend()
        client._graphql = AsyncMock(return_value={"guildGetRawLogs": payload})
        with pytest.raises(HLLBackendError):
            await client.get_killfeed_logs()
        assert client._raw_logs_fetched_at is None
    asyncio.run(run())


def test_raw_kill_reaches_broadcast_end_to_end(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(module.time, "time", lambda: 1785772800)
    client = backend()
    logs = []

    async def graphql(query, variables):
        if "guildGetRawLogs" in query:
            return {"guildGetRawLogs": {"success": True, "logs": list(logs)}}
        return {"guildSendBroadcast": {"success": True}}

    client._graphql = AsyncMock(side_effect=graphql)
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        cog = BroadcastKillfeed(Mock())
        cog.enabled.add("server_2")
        await cog._tick("server_2")
        logs.append({"timestamp": "2026-08-03T16:00:00Z", "message": "TEAM KILL: A(Allies/123) -> B(Allies/456) with RIFLE"})
        client._raw_logs_fetched_at -= 16
        await cog._tick("server_2")
        assert client._graphql.call_args.args[1]["input"]["message"] == "[TK] A [RIFLE] B"
        assert cog.diagnostics["server_2"]["recognised_kills"] == 1
        assert cog.diagnostics["server_2"]["recent_kills"] == 1
    asyncio.run(run())


def test_delayed_kill_displays_for_full_window_after_arrival():
    feed = RollingFeed()
    feed.ingest([], 1000)
    feed.ingest([kill(955)], 1001)
    assert feed.render(1045) == "SoldierOne [M1 GARAND] EnemyPlayer"
    feed.ingest([kill(955)], 1045)
    assert feed.render(1046) == ""


def test_raw_poll_fetches_again_15_seconds_after_request_start(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])

    async def run():
        client = backend()

        async def graphql(query, variables):
            clock[0] += 2  # Simulate a two-second round trip.
            return {"guildGetRawLogs": {"success": True, "logs": []}}

        client._graphql = AsyncMock(side_effect=graphql)
        await client.get_killfeed_logs()
        clock[0] = 1014.9
        await client.get_killfeed_logs()
        assert client._graphql.await_count == 1
        clock[0] = 1015
        await client.get_killfeed_logs()
        assert client._graphql.await_count == 2
    asyncio.run(run())
