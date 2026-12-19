import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest

from cogs.broadcast_killfeed import format_kill, _is_match_start
from cogs.event_map_requests import EventMapRequests
from cogs.frontline_web import FrontlineWeb
from config import hll_API_config as config
from hll_API_backend import CRCONBackendClient, HLLBackendError


@pytest.fixture
def client():
    return CRCONBackendClient({"crcon": {"panel_url": "http://127.0.0.1:8090/"}})


def ok(result):
    return 200, {"failed": False, "error": None, "result": result}


def test_request_headers_and_base_path(client, monkeypatch):
    monkeypatch.setenv("CRCON_API_KEY", "fixture")
    with patch("hll_API_backend.requests.request", return_value=Mock(
        status_code=200, text="{}", json=lambda: ok({})[1]
    )) as request:
        asyncio.run(client.get_mapvote_game_state())
    assert request.call_args.args == ("GET", "http://127.0.0.1:8090/api/get_gamestate")
    assert request.call_args.kwargs["headers"]["Authorization"] == "Bearer fixture"
    assert request.call_args.kwargs["allow_redirects"] is False


@pytest.mark.parametrize("response", [(403, {}), (302, None), (200, "html"),
                         (200, {"failed": True, "error": "rejected", "result": None}), ok(False)])
def test_failed_writes_are_errors(client, response):
    client._request = AsyncMock(return_value=response)
    with pytest.raises(HLLBackendError):
        asyncio.run(client.send_server_broadcast("test"))


@pytest.mark.parametrize("expiry", [None, "2099-01-01T00:00:00Z"])
def test_vip_protects_existing_access(client, expiry):
    client._request = AsyncMock(return_value=ok([{"player_id": "abc", "vip_expiration": expiry}]))
    asyncio.run(client.grant_vip_until("abc", "Winner", 2000000000))
    client._request.assert_awaited_once_with("GET", "get_vip_ids", None)


def test_timed_reward_and_individual_removal(client):
    client._request = AsyncMock(side_effect=[ok([]), ok(True), ok(True)])
    asyncio.run(client.grant_vip_until("abc", "Winner", 2000000000))
    assert client._request.await_args.args == ("POST", "add_vip", {
        "player_id": "abc", "description": "Winner", "expiration": "2033-05-18T03:33:20+00:00"})
    asyncio.run(client.remove_vip("abc"))
    assert client._request.await_args.args == ("POST", "remove_vip", {"player_id": "abc"})


def test_kill_feed_structured_events(client):
    client._request = AsyncMock(return_value=ok({"logs": [
        {"timestamp_ms": 1000, "action": "MATCH START"},
        {"timestamp_ms": 2000, "action": "KILL", "player_name_1": "A", "player_id_1": "abc",
         "player_name_2": "B", "player_id_2": "xyz", "weapon": "Rifle"},
    ]}))
    start, kill = asyncio.run(client.get_killfeed_logs())
    assert _is_match_start(start)
    assert format_kill(kill) == "A [Rifle] B"
    assert kill["data"]["killer_id"] == "abc"


def test_rotation_confirmation_never_replaces_rotation(client):
    client._request = AsyncMock(return_value=ok({"id": "other"}))
    with pytest.raises(HLLBackendError):
        asyncio.run(client.set_mapvote_next_map("winner"))
    client._request.assert_awaited_once_with("GET", "get_next_map", None)


def test_unknown_next_layer_and_disabled_shuffle(client):
    client._request = AsyncMock(side_effect=[ok(False), ok({"id": "unknown"})])
    assert asyncio.run(client._call("get_map_shuffle_enabled")) is False
    with pytest.raises(HLLBackendError):
        asyncio.run(client.set_mapvote_next_map("unknown"))
    assert all(call.args[0] == "GET" for call in client._request.await_args_list)


def test_map_and_sectors(client):
    layer = {"id": "foy_warfare", "game_mode": "warfare", "map": {
        "pretty_name": "Foy", "objectives": [["a", "b", "c"]] * 5}}
    client._request = AsyncMock(side_effect=[ok([layer]), ok([layer]), ok(layer), ok(["a", "b", "b", "c", "a"])])
    assert asyncio.run(client.get_available_maps())[0]["mapRconName"] == "foy_warfare"
    sectors = asyncio.run(client.get_all_sector_options())[0]
    assert EventMapRequests._sector_three_names(sectors) == ["a", "b", "c"]
    asyncio.run(client.set_sector_layout("foy_warfare", ["RANDOM"] * 2 + ["b"] + ["RANDOM"] * 2))
    assert client._request.await_args.args == ("POST", "set_game_layout",
                                              {"objectives": [None, None, "b", None, None]})


def test_admin_role_protection(client):
    client._request = AsyncMock(return_value=ok([{"player_id": "abc", "role": "Owner"}]))
    with pytest.raises(HLLBackendError):
        asyncio.run(client.grant_admin_cam("abc", "Player"))
    asyncio.run(client.revoke_admin_cam("abc"))
    assert all(call.args[0] == "GET" for call in client._request.await_args_list)


def test_status_and_server_scope(monkeypatch):
    monkeypatch.setenv("HLL_BACKEND_PROVIDER", "retired")
    assert config.get_hll_backend_status()["provider"] == "crcon"
    assert config.configured_servers({"server_2": "Public", "hllv": "HLLV"}) == {"server_2": "Public"}
    state = {"current_map": {"pretty_name": "Foy"}, "num_allied_players": 21, "num_axis_players": 23}
    assert EventMapRequests._player_count(state) == 44
    status = FrontlineWeb._normalise_server_status(state, "7DR")
    assert (status["map"], status["players"]) == ("Foy", 44)

def test_rules_acknowledged_once_with_boolean_result(client):
    from cogs.broadcast_killfeed import BroadcastKillfeed, RollingFeed
    cog = object.__new__(BroadcastKillfeed)
    cog.rules_next_at = {}
    cog.diagnostics = {}
    feed = RollingFeed()
    feed.rules_pending.append("VIP award")
    feed.rules_expires_at = float("inf")
    client._request = AsyncMock(return_value=ok(True))
    asyncio.run(cog._send_rules("server_2", client, feed))
    cog.rules_next_at.clear()
    asyncio.run(cog._send_rules("server_2", client, feed))
    client._request.assert_awaited_once_with("POST", "message_all_players", {"message": "VIP award"})
    assert not feed.rules_pending


def test_wrong_midpoint_is_reported(client):
    client._request = AsyncMock(side_effect=[ok({"id": "foy"}), ok(["a", "b", "wrong", "d", "e"])])
    with pytest.raises(HLLBackendError, match="Sector 3"):
        asyncio.run(client.set_sector_layout("foy", ["RANDOM", "RANDOM", "target", "RANDOM", "RANDOM"]))


def test_saved_raid_cannot_poll_retired_host():
    from cogs.raid import Raid
    raid = object.__new__(Raid)
    raid._fetch_public_json = AsyncMock()
    assert asyncio.run(raid._fetch_crcon_live_state("https://frostbite.bifrostgaming.com/hll/old")) is None
    raid._fetch_public_json.assert_not_called()


def test_retired_server_never_falls_back_to_public():
    from hll_API_backend import get_hll_backend_client, HLLBackendConfigError
    with pytest.raises(HLLBackendConfigError):
        get_hll_backend_client("hllv")
    assert isinstance(get_hll_backend_client("server_2"), CRCONBackendClient)


def test_layout_aborts_if_layer_changes_before_write(client):
    client._request = AsyncMock(return_value=ok({"id": "foy_warfare"}))
    with pytest.raises(HLLBackendError, match="Map changed"):
        asyncio.run(client.set_sector_layout("carentan_warfare", ["RANDOM"] * 5))
    client._request.assert_awaited_once_with("GET", "get_map", None)


def test_connected_count_uses_crcon_live_roster(client):
    client._request = AsyncMock(return_value=ok([{"player_id": "123"}]))
    assert asyncio.run(client.get_connected_player_count()) == 1
    client._request.assert_awaited_once_with("GET", "get_players", None)
