import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
import hll_API_backend as backend_module

from cogs import broadcast_killfeed as module
from cogs.broadcast_killfeed import BroadcastKillfeed, RollingFeed, format_kill
from hll_API_backend import BifrostBackendClient, HLLBackendError


def kill(stamp=1000, killer="SoldierOne", **extra):
    return {"action": "KILL", "timestamp_ms": stamp * 1000,
            "data": {"killer": killer, "victim": "EnemyPlayer", "weapon": "M1 GARAND"}, **extra}


def match_start(stamp=1000):
    return {"timestamp_ms": stamp * 1000, "data": {"message": "[0 sec (1000)] MATCH START Carentan Warfare"}}


def test_new_match_discards_old_pages_and_shows_welcome_before_new_kills():
    feed = RollingFeed()
    feed.ingest([], 1000)
    old = [kill(killer=f"Old{i}") for i in range(12)]
    feed.ingest(old, 1000)
    feed.acknowledge(1000)
    events = old + [kill(1002, "NewPlayer"), match_start(1001)]
    feed.ingest(events, 1002)
    assert feed.render(1002) == module.WELCOME_MESSAGE
    assert list(feed.pending) == ["NewPlayer [M1 GARAND] EnemyPlayer"]
    feed.acknowledge(1002)
    feed.ingest(events + [kill(999, "LateOldPlayer")], 1003)
    assert feed.render(1011) == module.WELCOME_MESSAGE
    assert feed.render(1012) == "NewPlayer [M1 GARAND] EnemyPlayer"
    assert feed.kill_counts == {"NewPlayer": 1}


@pytest.mark.parametrize("event", [
    match_start(),
    {"action": "MATCH_START", "timestamp_ms": 1000000},
    {"action": "MATCH STARTED", "timestamp_ms": 1000000, "data": "{}"},
])
def test_match_start_formats_and_same_timestamp_kills(event):
    feed = RollingFeed()
    feed.ingest([], 999)
    feed.ingest([kill(), event], 1000)
    assert feed.render(1000) == module.WELCOME_MESSAGE
    assert len(feed.pending) == 1
    assert feed.kill_counts == {"SoldierOne": 1}


def test_award_is_once_per_match_excludes_teamkills_and_deduplicates():
    feed = RollingFeed()
    feed.award = {"kills": 2}
    feed.ingest([], 999)
    events = [match_start(), kill(1001), kill(1002, action="TEAM KILL")]
    feed.ingest(events, 1002)
    assert len(feed.announcements) == 1
    assert feed.render(1002) == module.WELCOME_MESSAGE
    feed.acknowledge(1002)
    events += [kill(1003), kill(1004, "RunnerUp"), kill(1005, "RunnerUp")]
    feed.ingest(events, 1005)
    feed.ingest(events, 1006)
    assert list(feed.announcements) == ["SoldierOne, congrats on reaching 2 kills"]
    assert feed.render(1012) == feed.announcements[0]
    feed.ingest([match_start(1020), kill(1021, "RunnerUp"), kill(1022, "RunnerUp")], 1022)
    assert feed.render(1022).startswith(module.WELCOME_MESSAGE)
    assert list(feed.announcements)[1] == "RunnerUp, congrats on reaching 2 kills"


def test_award_tracks_raw_player_id_across_name_changes():
    feed = RollingFeed()
    feed.award = {"kills": 2}
    feed.ingest([], 999)
    feed.ingest([match_start()], 1000)
    for stamp, name in [(1001, "Original"), (1002, "Renamed")]:
        feed.ingest([{"timestamp_ms": stamp * 1000, "data": {
            "message": f"KILL: {name}(Allies/123) -> Enemy(Axis/456) with RIFLE"
        }}], stamp)
    assert feed.kill_counts == {"123": 2}
    assert list(feed.announcements)[1] == "Renamed, congrats on reaching 2 kills"


def test_baseline_does_not_replay_welcome_or_old_award():
    feed = RollingFeed()
    feed.award = {"kills": 1}
    feed.ingest([match_start(), kill(1001)], 1002)
    assert feed.render(1002) == ""
    assert feed.award_won
    feed.ingest([kill(1003, "RunnerUp")], 1003)
    assert not feed.announcements


def test_welcome_and_award_retry_without_consuming_kills(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))
    clock = [1001.0]
    monkeypatch.setattr(module.time, "time", lambda: clock[0])
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    client = Mock(provider="bifrost", send_server_broadcast=AsyncMock(side_effect=HLLBackendError("down", retry_after=1)),
                  send_mapvote_message_to_all=AsyncMock(return_value={"playersNotified": 1}))
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        cog = BroadcastKillfeed(Mock())
        cog.enabled.add("server_2")
        feed = RollingFeed()
        feed.award = {"kills": 1}
        feed.ingest([], 999)
        feed.ingest([match_start(), kill(1001)], 1001)
        cog.feeds["server_2"] = feed
        welcome, winner = feed.announcements
        with pytest.raises(HLLBackendError):
            await cog._display_tick("server_2")
        assert list(feed.announcements) == [welcome, winner]
        assert len(feed.pending) == 1
        client.send_server_broadcast.side_effect = None
        for stamp, expected in [(1002, welcome), (1012, winner), (1022, "SoldierOne [M1 GARAND] EnemyPlayer")]:
            clock[0] = stamp
            await cog._display_tick("server_2")
            client.send_server_broadcast.assert_awaited_with(expected)
        assert feed.shown == 1
        assert not feed.announcements
        assert not feed.pending
    asyncio.run(run())


def test_award_command_persists_per_server_and_can_disable(monkeypatch, tmp_path):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(module, "STATE_FILE", str(path))
    client = Mock(provider="bifrost", get_killfeed_logs=AsyncMock(return_value=[]), send_server_broadcast=AsyncMock())
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        interaction = Mock(response=Mock(defer=AsyncMock()), followup=Mock(send=AsyncMock()))
        cog = BroadcastKillfeed(Mock())
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "on", "hllv", 50)
        award = {"kills": 50}
        assert BroadcastKillfeed(Mock()).awards == {"hllv": award}
        assert cog.feeds["hllv"].award == award
        assert "First to 50 enemy kills" in cog._status_text("hllv")
        assert "Awards: disabled" in cog._status_text("server_2")
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "on", "hllv", awards=False)
        assert not BroadcastKillfeed(Mock()).awards
        assert cog.feeds["hllv"].award is None
    asyncio.run(run())


def test_legacy_award_message_is_ignored_when_loading(monkeypatch, tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"hllv": True, "awards": {
        "hllv": {"kills": 50, "message": "Old prize text"}
    }}))
    monkeypatch.setattr(module, "STATE_FILE", str(path))
    cog = BroadcastKillfeed(Mock())
    assert cog.awards == {"hllv": {"kills": 50}}
    assert "Old prize text" not in cog._status_text("hllv")


@pytest.mark.parametrize("kwargs", [
    {"awards": True}, {"awards": False, "award_kills": 10},
])
def test_invalid_award_settings_do_not_enable_feed(monkeypatch, tmp_path, kwargs):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(module, "STATE_FILE", str(path))

    async def run():
        interaction = Mock(response=Mock(defer=AsyncMock()), followup=Mock(send=AsyncMock()))
        cog = BroadcastKillfeed(Mock())
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "on", **kwargs)
        assert not cog.enabled
        assert not path.exists()
    asyncio.run(run())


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
    feed.acknowledge(1001)
    feed.ingest([kill(1001)], 1002)
    assert feed.render(1002).count("M1 GARAND") == 1
    assert feed.render(1046) == ""


def test_burst_is_shown_in_pages_without_discarding_kills():
    feed = RollingFeed()
    feed.ingest([], 1000)
    feed.ingest([kill(killer=f"Player{i}") for i in range(9)], 1000)
    lines = feed.render(1000).splitlines()
    assert len(lines) == 5
    assert lines[0].startswith("Player0")
    assert lines[-1].startswith("Player4")
    assert len(feed.pending) == 9  # Preview does not consume a page.
    feed.acknowledge(1000)
    assert len(feed.pending) == 4
    assert feed.render(1009).splitlines() == lines
    second_page = feed.render(1010).splitlines()
    assert len(second_page) == 4
    assert second_page[0].startswith("Player5")
    assert second_page[-1].startswith("Player8")
    feed.acknowledge(1010)
    assert not feed.pending
    assert feed.shown == 9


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
    feed.acknowledge(1001)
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


def test_twelve_kills_all_reach_banner_without_extra_log_polls(monkeypatch, tmp_path):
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
        client.get_killfeed_logs.return_value = [kill(killer=f"Player{i}") for i in range(12)]
        await cog._tick("server_2")
        feed = cog.feeds["server_2"]
        assert len(feed.pending) == 7
        for stamp in (1001, 1009, 1010, 1011, 1020):
            clock[0] = stamp
            await cog._display_tick("server_2")
        pages = [call.args[0] for call in client.send_server_broadcast.await_args_list if call.args[0]]
        assert [len(page.splitlines()) for page in pages] == [5, 5, 2]
        assert [line.split(" [")[0] for page in pages for line in page.splitlines()] == [f"Player{i}" for i in range(12)]
        assert feed.shown == 12
        assert not feed.pending
        assert client.get_killfeed_logs.await_count == 2
        clock[0] = 1065
        await cog._display_tick("server_2")
        client.send_server_broadcast.assert_awaited_with("")
    asyncio.run(run())


def test_failed_page_send_preserves_queue_for_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(module.time, "time", lambda: 1000)
    clock = [1000]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    client = Mock(provider="bifrost", send_server_broadcast=AsyncMock(side_effect=HLLBackendError("down")))
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        cog = BroadcastKillfeed(Mock())
        cog.enabled.add("server_2")
        feed = RollingFeed()
        feed.ingest([], 1000)
        feed.ingest([kill(killer=f"Player{i}") for i in range(12)], 1000)
        cog.feeds["server_2"] = feed
        expected = feed.render(1000)
        with pytest.raises(HLLBackendError, match="down"):
            await cog._display_tick("server_2")
        assert len(feed.pending) == 12
        assert feed.shown == 0
        assert feed.last_sent is None
        client.send_server_broadcast.side_effect = None
        await cog._display_tick("server_2")
        assert client.send_server_broadcast.await_count == 1
        clock[0] += 60
        await cog._display_tick("server_2")
        client.send_server_broadcast.assert_awaited_with(expected)
        assert len(feed.pending) == 7
        assert feed.shown == 5
    asyncio.run(run())


def test_waiting_kills_do_not_expire_and_new_kills_join_end():
    feed = RollingFeed()
    feed.ingest([], 1000)
    first = [kill(killer=f"Player{i}") for i in range(12)]
    feed.ingest(first, 1000)
    feed.acknowledge(1000)
    feed.ingest(first + [kill(1001, killer="NewPlayer")], 1001)
    assert len(feed.pending) == 8
    feed.acknowledge(1300)
    remaining = feed.render(1310).splitlines()
    assert [line.split(" [")[0] for line in remaining] == ["Player10", "Player11", "NewPlayer"]
    feed.acknowledge(1310)
    assert feed.shown == 13
    assert not feed.pending


def test_identical_looking_pages_are_sent_as_distinct_batches(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))
    clock = [1010]
    monkeypatch.setattr(module.time, "time", lambda: clock[0])
    client = Mock(provider="bifrost", send_server_broadcast=AsyncMock())
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        cog = BroadcastKillfeed(Mock())
        cog.enabled.add("server_2")
        feed = RollingFeed()
        feed.ingest([], 1000)
        feed.ingest([kill(1000 + i) for i in range(10)], 1010)
        cog.feeds["server_2"] = feed
        await cog._display_tick("server_2")
        clock[0] = 1020
        await cog._display_tick("server_2")
        assert client.send_server_broadcast.await_count == 2
        assert feed.shown == 10
        assert not feed.pending
    asyncio.run(run())


def test_slow_send_does_not_use_up_page_display_time(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))
    clock = [1000]
    monkeypatch.setattr(module.time, "time", lambda: clock[0])

    async def send(message):
        clock[0] += 20

    client = Mock(provider="bifrost", send_server_broadcast=AsyncMock(side_effect=send))
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        cog = BroadcastKillfeed(Mock())
        cog.enabled.add("server_2")
        feed = RollingFeed()
        feed.ingest([], 1000)
        feed.ingest([kill(killer=f"Player{i}") for i in range(6)], 1000)
        cog.feeds["server_2"] = feed
        await cog._display_tick("server_2")
        assert feed.page_started == 1020
        clock[0] = 1029
        await cog._display_tick("server_2")
        assert client.send_server_broadcast.await_count == 1
    asyncio.run(run())


def test_raw_text_rate_limit_carries_one_second_retry():
    async def run():
        client = backend()
        client._graphql = AsyncMock(return_value={"guildGetRawLogs": {
            "success": False,
            "error": "Rate limited. Please wait 1 seconds before requesting raw logs again.",
        }})
        with pytest.raises(HLLBackendError) as failure:
            await client.get_killfeed_logs()
        assert failure.value.retry_after == 1
    asyncio.run(run())


def test_log_rate_limit_retries_promptly_without_stopping_pages(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))
    clock = [1000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(module.time, "time", lambda: clock[0])
    message = "Rate limited. Please wait 1 seconds before requesting raw logs again."
    client = Mock(provider="bifrost", send_server_broadcast=AsyncMock(),
                  get_killfeed_logs=AsyncMock(side_effect=[HLLBackendError(message, retry_after=1), []]))
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        cog = BroadcastKillfeed(Mock())
        cog.enabled.add("server_2")
        feed = RollingFeed()
        feed.ingest([], 1000)
        feed.ingest([kill(killer=f"Player{i}") for i in range(6)], 1000)
        cog.feeds["server_2"] = feed
        await cog._run_tick("server_2")
        assert cog.next_poll_at["server_2"] == 1001
        await cog._run_tick("server_2", display_only=True)
        assert feed.shown == 5  # Log cooldown must not freeze broadcasts.
        assert cog.diagnostics["server_2"]["log_error"] == message
        clock[0] = 1000.5
        await cog._run_tick("server_2")
        assert client.get_killfeed_logs.await_count == 1
        clock[0] = 1001
        await cog._run_tick("server_2")
        assert client.get_killfeed_logs.await_count == 2
        assert cog.diagnostics["server_2"]["log_error"] is None
        clock[0] = 1010
        await cog._run_tick("server_2", display_only=True)
        assert feed.shown == 6
        clock[0] = 1016
        await cog._run_tick("server_2")
        assert client.get_killfeed_logs.await_count == 2  # Normal interval is 16 seconds.
    asyncio.run(run())


def test_broadcast_cooldown_does_not_stop_log_polling(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))
    client = Mock(provider="bifrost", get_killfeed_logs=AsyncMock(return_value=[]),
                  send_server_broadcast=AsyncMock(side_effect=HLLBackendError("limited", retry_after=30)))
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        cog = BroadcastKillfeed(Mock())
        cog.enabled.add("server_2")
        await cog._run_tick("server_2")
        assert "server_2" in cog.display_retry_at
        await cog._tick("server_2")
        assert client.get_killfeed_logs.await_count == 2
        assert client.send_server_broadcast.await_count == 1
        assert cog.diagnostics["server_2"]["broadcast_error"] == "limited"
    asyncio.run(run())


@pytest.mark.parametrize("operation,retry", [("oauth", 1800), ("graphql", 120)])
def test_long_api_cooldowns_are_returned_without_sleeping(monkeypatch, operation, retry):
    client = backend()
    monkeypatch.setattr(client, "_client_credentials", lambda: ("test-id", "test-secret"))
    payload = {"errors": [{"message": "Rate limited", "extensions": {"retryAfter": retry}}]}
    response = Mock(status_code=429)
    monkeypatch.setattr(backend_module.requests, "post", Mock(return_value=response))
    monkeypatch.setattr(backend_module, "_parse_response_payload", lambda response: payload)
    sleep = AsyncMock()
    monkeypatch.setattr(backend_module.asyncio, "sleep", sleep)

    async def run():
        if operation == "graphql":
            client._get_access_token = AsyncMock(return_value="test-token")
        with pytest.raises(HLLBackendError) as failure:
            if operation == "oauth":
                await client._get_access_token()
            else:
                await client._graphql("query { test }", {})
        assert failure.value.retry_after == retry
        sleep.assert_not_awaited()
    asyncio.run(run())


def test_hung_request_times_out_releases_lock_and_keeps_queue(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(module, "WORKER_TIMEOUT_SECONDS", 0.02)

    async def run():
        async def stalled():
            await asyncio.Event().wait()

        client = Mock(provider="bifrost", get_killfeed_logs=AsyncMock(side_effect=stalled),
                      send_server_broadcast=AsyncMock())
        monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)
        cog = BroadcastKillfeed(Mock())
        cog.enabled.add("server_2")
        feed = RollingFeed()
        feed.ingest([], 1000)
        feed.ingest([kill()], 1000)
        cog.feeds["server_2"] = feed
        await cog._bounded_tick("server_2")
        assert "timed out" in cog.diagnostics["server_2"]["log_error"]
        assert not cog.locks["server_2"].locked()
        assert len(feed.pending) == 1
        cog.retry_at.clear()
        cog.next_poll_at.clear()
        client.get_killfeed_logs.side_effect = None
        client.get_killfeed_logs.return_value = []
        await cog._bounded_tick("server_2")
        assert feed.shown == 1
        assert cog.diagnostics["server_2"]["log_error"] is None
    asyncio.run(run())


def test_stalled_hllv_worker_does_not_block_public(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))

    async def run():
        async def stalled():
            await asyncio.Event().wait()

        public = Mock(provider="bifrost", get_killfeed_logs=AsyncMock(return_value=[]), send_server_broadcast=AsyncMock())
        hllv = Mock(provider="bifrost", get_killfeed_logs=AsyncMock(side_effect=stalled), send_server_broadcast=AsyncMock())
        monkeypatch.setattr(module, "get_hll_backend_client", lambda server: public if server == "server_2" else hllv)
        cog = BroadcastKillfeed(Mock())
        cog.enabled.update(("server_2", "hllv"))
        cog._launch_worker("hllv")
        cog._launch_worker("server_2")
        await asyncio.wait_for(cog._workers["server_2", False], timeout=0.5)
        assert cog.diagnostics["server_2"]["last_poll"]
        assert not cog._workers["hllv", False].done()
        assert "running" not in cog._status_text("server_2")  # Schedulers were not started in this test.
        await cog.cog_unload()
        assert not cog._workers
    asyncio.run(run())


def test_status_responds_while_worker_holds_server_lock(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))

    async def run():
        cog = BroadcastKillfeed(Mock())
        interaction = Mock(response=Mock(defer=AsyncMock()), followup=Mock(send=AsyncMock()))
        async with cog.locks["server_2"]:
            await asyncio.wait_for(BroadcastKillfeed.killfeed.callback(cog, interaction, "status"), timeout=0.1)
        text = interaction.followup.send.call_args.args[0]
        assert "Schedulers:" in text
        assert "Active workers:" in text
    asyncio.run(run())


def test_watchdog_restarts_stopped_scheduler_without_resetting_feed(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "settings.json"))

    async def run():
        cog = BroadcastKillfeed(Mock(wait_until_ready=AsyncMock()))
        feed = RollingFeed()
        feed.shown = 22
        cog.feeds["server_2"] = feed
        await cog.cog_load()
        cog.watchdog.cancel()
        await asyncio.gather(cog.watchdog.get_task(), return_exceptions=True)
        original = cog.poll.get_task()
        cog.poll.cancel()
        await asyncio.gather(original, return_exceptions=True)
        assert not cog.poll.is_running()
        await cog.watchdog.coro(cog)
        assert cog.poll.is_running()
        assert cog.poll.get_task() is not original
        assert cog.feeds["server_2"].shown == 22
        await cog.cog_unload()
    asyncio.run(run())


@pytest.mark.parametrize("status,payload", [
    (401, {"message": "Unauthorized"}),
    (200, {"errors": [{"message": "No access token provided. This endpoint requires a Guild OAuth2 access token."}]}),
    (200, {"data": {"guildGetRawLogs": {"success": False, "error": "No access token provided."}}}),
    (200, {"errors": [{"message": "Authentication required", "extensions": {"code": "UNAUTHENTICATED"}}]}),
])
def test_auth_rejection_refreshes_once_and_sends_new_bearer_header(monkeypatch, caplog, status, payload):
    client = backend()
    client.max_rate_limit_retries = 1
    client._access_token = "old-test-token"
    client._access_token_expires_at = module.time.time() + 3600
    monkeypatch.setattr(client, "_client_credentials", lambda: ("test-id", "test-secret"))
    success = {"data": {"guildGetRawLogs": {"success": True, "logs": []}}}
    post = Mock(side_effect=[
        Mock(status_code=status, payload=payload),
        Mock(status_code=200, payload={"access_token": "fresh-test-token", "expires_in": 3600}),
        Mock(status_code=200, payload=success),
    ])
    monkeypatch.setattr(backend_module.requests, "post", post)
    monkeypatch.setattr(backend_module, "_parse_response_payload", lambda response: response.payload)

    async def run():
        assert await client._graphql("query { guildGetRawLogs }", {}) == success["data"]
        calls = post.call_args_list
        assert len(calls) == 3
        assert calls[0].kwargs["headers"]["Authorization"] == "Bearer old-test-token"
        assert calls[1].args[0] == client.oauth_url
        assert calls[2].kwargs["headers"]["Authorization"] == "Bearer fresh-test-token"
        assert "old-test-token" not in caplog.text
        assert "fresh-test-token" not in caplog.text
        assert "test-secret" not in caplog.text
    asyncio.run(run())


def test_replacement_token_rejection_stops_without_refresh_loop(monkeypatch):
    client = backend()
    client._access_token = "old-test-token"
    client._access_token_expires_at = module.time.time() + 3600
    monkeypatch.setattr(client, "_client_credentials", lambda: ("test-id", "test-secret"))
    rejected = {"errors": [{"message": "No access token provided."}]}
    post = Mock(side_effect=[
        Mock(status_code=200, payload=rejected),
        Mock(status_code=200, payload={"access_token": "fresh-test-token", "expires_in": 3600}),
        Mock(status_code=200, payload=rejected),
    ])
    monkeypatch.setattr(backend_module.requests, "post", post)
    monkeypatch.setattr(backend_module, "_parse_response_payload", lambda response: response.payload)

    async def run():
        with pytest.raises(HLLBackendError, match="authentication rejected the replacement token"):
            await client._graphql("query { guildGetRawLogs }", {})
        assert post.call_count == 3
    asyncio.run(run())


@pytest.mark.parametrize("status,payload", [
    (403, {"message": "You do not own this server"}),
    (200, {"data": {"guildSendBroadcast": {"success": True}}, "errors": [{"message": "No access token provided."}]}),
])
def test_permission_errors_and_partial_success_are_not_replayed(monkeypatch, status, payload):
    client = backend()
    client._get_access_token = AsyncMock(return_value="test-token")
    post = Mock(return_value=Mock(status_code=status, payload=payload))
    monkeypatch.setattr(backend_module.requests, "post", post)
    monkeypatch.setattr(backend_module, "_parse_response_payload", lambda response: response.payload)

    async def run():
        with pytest.raises(HLLBackendError):
            await client._graphql("mutation { guildSendBroadcast }", {})
        assert post.call_count == 1
        assert client._get_access_token.await_count == 1
    asyncio.run(run())
