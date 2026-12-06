import asyncio
import json
from collections import deque
from unittest.mock import AsyncMock, Mock

import pytest

from cogs import broadcast_killfeed as module
from cogs.broadcast_killfeed import BroadcastKillfeed, RollingFeed
from cogs.killfeed_challenges import (
    CHALLENGE_NAMES, DEFAULT_CHALLENGES, active_challenges, rules_messages,
)
from hll_API_backend import BifrostBackendClient, HLLBackendError


def event(stamp, killer="Alice", victim="Enemy", weapon="RIFLE", action="KILL", killer_id=None):
    killer_id = killer_id or killer + "-id"
    return {"timestamp_ms": stamp * 1000, "data": {"message":
        f"{action}: {killer}(Allies/{killer_id}) -> {victim}(Axis/{victim}-id) with {weapon}"}}


def feed_for(challenges=None):
    feed = RollingFeed()
    feed.award = {"challenges": challenges if challenges is not None else DEFAULT_CHALLENGES}
    feed.ingest([], 999)
    feed.ingest([{"action": "MATCH START", "timestamp_ms": 1000000}], 1000)
    return feed


def ingest(feed, *events):
    feed.ingest(list(events), max(item["timestamp_ms"] for item in events) / 1000)


def test_first_blood_means_first_enemy_kill_only():
    feed = feed_for({"first_blood": {"target": 1, "months": 3}})
    ingest(feed, event(1001, action="TEAM KILL"), event(1002, killer="Bob"), event(1003))
    assert feed.tracker.winners == {"first_blood": "Bob-id"}
    assert len(feed.vip_awards) == 1
    assert feed.vip_awards[0]["player_name"] == "Bob"
    assert list(feed.announcements)[1] == "Bob, congrats on winning First blood!"


@pytest.mark.parametrize("death", [
    event(1003, killer="Enemy", victim="Alice"),
    event(1003, killer="Friend", victim="Alice", action="TEAM KILL"),
    event(1003, killer="Alice", victim="Alice"),
    {"timestamp_ms": 1003000, "data": {"message": "SUICIDE: Alice(Allies/Alice-id)"}},
    {"timestamp_ms": 1003000, "action": "DEATH", "data": {"victim": {"name": "Alice", "playerId": "Alice-id"}}},
])
def test_kill_streak_resets_on_death_including_suicides_and_teamkills(death):
    feed = feed_for({"kill_streak": {"target": 3, "months": 3}})
    ingest(feed, event(1001), event(1002), death, event(1004), event(1005))
    assert not feed.vip_awards
    ingest(feed, event(1006))
    assert feed.vip_awards[0]["challenge"] == "kill_streak"


@pytest.mark.parametrize("gap,expected", [(4, True), (5, True), (6, False), (10, False)])
def test_quick_double_uses_log_timestamps_across_polls(gap, expected):
    feed = feed_for({"quick_double": {"target": 2, "months": 3}})
    ingest(feed, event(1001))
    ingest(feed, event(1001 + gap))
    assert bool(feed.vip_awards) is expected


def test_default_kill_streak_requires_seven_kills():
    feed = feed_for({"kill_streak": DEFAULT_CHALLENGES["kill_streak"]})
    ingest(feed, *(event(1000 + i) for i in range(1, 7)))
    assert not feed.vip_awards
    ingest(feed, event(1007))
    assert feed.vip_awards[0]["challenge"] == "kill_streak"
    assert feed.vip_awards[0]["kills"] == 7


@pytest.mark.parametrize("weapon", ["M1911", "LUGER P08", "WALTHER P38", "TOKAREV TT33", "WEBLEY MK VI"])
def test_sidearm_excludes_rifles_and_teamkills(weapon):
    feed = feed_for({"sidearm": {"target": 2, "months": 3}})
    ingest(feed, event(1001), event(1002, weapon=weapon, action="TEAM KILL"), event(1003, weapon=weapon))
    assert not feed.vip_awards
    ingest(feed, event(1004, weapon=weapon))
    assert feed.vip_awards[0]["challenge"] == "sidearm"


@pytest.mark.parametrize("weapon", ["US SHOVEL", "FELDSPATEN", "M3 KNIFE", "MACHETE"])
def test_first_melee_kill(weapon):
    feed = feed_for({"melee": {"target": 1, "months": 3}})
    ingest(feed, event(1001), event(1002, weapon=weapon))
    assert feed.vip_awards[0]["challenge"] == "melee"


def test_one_prize_per_player_leaves_other_challenges_open():
    feed = feed_for({"first_blood": {"target": 1, "months": 3}, "quick_double": {"target": 2, "months": 3}})
    ingest(feed, event(1001), event(1002), event(1003, killer="Bob"), event(1004, killer="Bob"))
    assert [(r["player_name"], r["challenge"]) for r in feed.vip_awards] == [
        ("Alice", "first_blood"), ("Bob", "quick_double")]
    assert len(feed.tracker.rewarded) == 2


def test_duplicate_logs_do_not_complete_challenges():
    feed = feed_for({"quick_double": {"target": 2, "months": 3}})
    kill = event(1001)
    ingest(feed, kill, kill)
    ingest(feed, kill)
    assert not feed.vip_awards


def test_new_match_resets_all_challenges_but_keeps_earned_vip():
    feed = feed_for({"first_blood": {"target": 1, "months": 3}})
    ingest(feed, event(1001))
    feed.ingest([{"action": "MATCH START", "timestamp_ms": 1010000}], 1010)
    assert not feed.tracker.winners
    assert not feed.tracker.rewarded
    assert not feed.kill_counts
    assert len(feed.vip_awards) == 1
    assert len(feed.rules_pending) == len(rules_messages(feed.award))
    ingest(feed, event(1011))
    assert len(feed.vip_awards) == 2


def test_baseline_never_replays_challenge_announcements_or_rewards():
    feed = RollingFeed()
    feed.award = {"challenges": DEFAULT_CHALLENGES}
    feed.ingest([{"action": "MATCH START", "timestamp_ms": 1000000}, event(1001)], 1002)
    assert not feed.announcements
    assert not feed.rules_pending
    assert not feed.vip_awards
    ingest(feed, event(1003))
    assert not feed.vip_awards  # Already won first blood in the baseline.


def test_rules_fit_endpoint_and_describe_only_selected_challenges():
    messages = rules_messages({"challenges": DEFAULT_CHALLENGES})
    assert all(0 < len(message) <= 200 for message in messages)
    joined = " ".join(messages).lower()
    assert "comeback" not in joined and "longest streak" not in joined
    assert "weapon specialist" not in joined
    assert "kill streak - 7 enemy kills without dying" in joined
    assert "quick double - 2 enemy kills within 5 seconds" in joined
    assert all(message.startswith("Reward is 3 months VIP, enemy kills only, first to reach!\n") for message in messages)
    assert len(messages) > 1
    assert len(rules_messages({"kills": 50})) == 1
    verbose = {name: {**settings, "target": 10000} for name, settings in DEFAULT_CHALLENGES.items()}
    assert all(len(message) <= 200 for message in rules_messages({"challenges": verbose}))


def test_rules_headers_use_each_challenges_reward_duration():
    messages = rules_messages({"challenges": {
        "first_blood": {"target": 1, "months": 1},
        "kill_streak": {"target": 7, "months": 3},
    }})
    assert len(messages) == 2
    assert messages[0].startswith("Reward is 1 months VIP, enemy kills only, first to reach!\n")
    assert messages[1].startswith("Reward is 3 months VIP, enemy kills only, first to reach!\n")
    assert "First blood - First Enemy kill" in messages[0]
    assert "Kill streak - 7 enemy kills without dying" in messages[1]
    assert all(len(message) <= 200 for message in messages)


def test_rules_put_each_challenge_on_its_own_line_including_35_kill_target():
    challenges = {**DEFAULT_CHALLENGES, "kills": {"target": 35, "months": 3}}
    messages = rules_messages({"challenges": challenges})
    assert all(len(message) <= 200 for message in messages)
    lines = [line for message in messages for line in message.splitlines()]
    for rule in ("First blood - First Enemy kill", "Kill streak - 7 enemy kills without dying",
                 "Quick double - 2 enemy kills within 5 seconds", "Sidearm showdown - 3 pistol kills",
                 "Melee champion - First enemy melee kill", "Kill Target - First to 35 enemy kills"):
        assert rule in lines
    assert all(";" not in message and "\\n" not in message for message in messages)


def test_rules_pace_retry_zero_players_and_do_not_repeat_success(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "settings.json")
    clock = [1000.0]
    monkeypatch.setattr(module.time, "time", lambda: clock[0])
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    client = Mock(send_mapvote_message_to_all=AsyncMock(side_effect=[
        {"playersNotified": 0}, HLLBackendError("limited", retry_after=10),
        {"playersNotified": 10}, {"playersNotified": 10},
    ]))

    async def run():
        cog = BroadcastKillfeed(Mock())
        feed = feed_for({"first_blood": {"target": 1, "months": 3}})
        feed.rules_pending = deque(["Rules intro", "Rules details"])
        original = list(feed.rules_pending)
        await cog._send_rules("server_2", client, feed)
        assert list(feed.rules_pending) == original
        clock[0] = 1005
        await cog._send_rules("server_2", client, feed)
        assert client.send_mapvote_message_to_all.await_count == 1
        clock[0] = 1006
        await cog._send_rules("server_2", client, feed)
        assert "limited" in cog.diagnostics["server_2"]["rules_error"]
        clock[0] = 1015
        await cog._send_rules("server_2", client, feed)
        assert client.send_mapvote_message_to_all.await_count == 2
        for stamp in [1016, 1022, 1028]:
            clock[0] = stamp
            await cog._send_rules("server_2", client, feed)
        assert not feed.rules_pending
        calls = client.send_mapvote_message_to_all.await_args_list
        assert [call.args[0] for call in calls] == [original[0]] * 3 + [original[1]]
    asyncio.run(run())


def test_challenge_configuration_persists_and_keeps_legacy_kill_target(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "settings.json")
    client = Mock(provider="bifrost", get_killfeed_logs=AsyncMock(return_value=[]))
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        cog = BroadcastKillfeed(Mock())
        interaction = Mock(response=Mock(defer=AsyncMock()), followup=Mock(send=AsyncMock()))
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "on", award_kills=50)
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "on", challenge="all")
        saved = BroadcastKillfeed(Mock()).awards
        assert set(active_challenges(saved["server_2"])) == set(CHALLENGE_NAMES)
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "on", challenge="kill_streak",
                                                award_kills=8, vip_months=1)
        current = active_challenges(BroadcastKillfeed(Mock()).awards["server_2"])
        assert current["kill_streak"] == {"target": 8, "months": 1}
        assert current["kills"]["target"] == 50
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "on", award_kills=100)
        assert active_challenges(cog.awards["server_2"])["kills"]["target"] == 100
        assert "First blood" in cog._status_text("server_2")
    asyncio.run(run())


def test_multiple_challenge_rewards_saved_and_durable_player_cap(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "settings.json")
    cog = BroadcastKillfeed(Mock())
    feed = feed_for({"first_blood": {"target": 1, "months": 3}, "quick_double": {"target": 2, "months": 3}})
    ingest(feed, event(1001), event(1002, killer="Bob"), event(1003, killer="Bob"))
    cog._save_new_vip_awards("server_2", feed)
    assert len(cog.vip_awards) == 2
    duplicate = dict(next(iter(cog.vip_awards.values())), challenge="melee")
    feed.vip_awards.append(duplicate)
    restarted = BroadcastKillfeed(Mock())
    restarted._save_new_vip_awards("server_2", feed)
    assert len(restarted.vip_awards) == 2


@pytest.mark.parametrize("kwargs", [
    {"challenge": "comeback"}, {"challenge": "first_blood", "award_kills": 5},
    {"challenge": "all", "award_kills": 10}, {"challenge": "weapon_specialist"},
])
def test_invalid_configuration_is_rejected(monkeypatch, tmp_path, kwargs):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(module, "STATE_FILE", path)

    async def run():
        cog = BroadcastKillfeed(Mock())
        interaction = Mock(response=Mock(defer=AsyncMock()), followup=Mock(send=AsyncMock()))
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "on", **kwargs)
        assert not cog.enabled
        assert not path.exists()
    asyncio.run(run())


def test_rules_test_sends_real_endpoint_shape_without_granting_vip(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "settings.json")
    client = BifrostBackendClient({"bifrost": {"server_id": "test-server"}})
    client._graphql = AsyncMock(return_value={"guildSendMessageToAll": {"success": True, "playersNotified": 1}})
    monkeypatch.setattr(module, "get_hll_backend_client", lambda server: client)

    async def run():
        cog = BroadcastKillfeed(Mock())
        cog.awards["server_2"] = {"challenges": DEFAULT_CHALLENGES}
        interaction = Mock(response=Mock(defer=AsyncMock()), followup=Mock(send=AsyncMock()))
        await BroadcastKillfeed.killfeed.callback(cog, interaction, "rules_test")
        query, variables = client._graphql.call_args.args
        assert "guildSendMessageToAll(input: $input)" in query
        assert variables["input"]["serverId"] == "test-server"
        assert len(variables["input"]["message"]) <= 200
        assert "\nFirst blood - First Enemy kill\n" in variables["input"]["message"]
        assert not cog.vip_awards
        assert not cog.enabled
        assert len(cog.feeds["server_2"].rules_pending) == len(rules_messages(cog.awards["server_2"])) - 1
    asyncio.run(run())


def test_rules_endpoint_preserves_rate_limit_delay():
    client = BifrostBackendClient({"bifrost": {"server_id": "test-server"}})
    client._graphql = AsyncMock(return_value={"guildSendMessageToAll": {
        "success": False, "error": "Rate limited. Please wait 30 seconds before requesting again."
    }})
    with pytest.raises(HLLBackendError) as failure:
        asyncio.run(client.send_mapvote_message_to_all("Rules"))
    assert failure.value.retry_after == 30


def test_rules_expire_and_are_replaced_by_next_match(monkeypatch, tmp_path):
    monkeypatch.setattr(module, "STATE_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(module.time, "time", lambda: 1200)
    cog = BroadcastKillfeed(Mock())
    client = Mock(send_mapvote_message_to_all=AsyncMock())
    feed = feed_for()
    asyncio.run(cog._send_rules("server_2", client, feed))
    assert not feed.rules_pending
    client.send_mapvote_message_to_all.assert_not_awaited()
    feed.start_match(1200)
    assert list(feed.rules_pending) == rules_messages(feed.award)


def test_saved_settings_remove_weapon_specialist_and_migrate_old_streak_default(monkeypatch, tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"server_2": True, "awards": {
        "server_2": {"challenges": {
            "weapon_specialist": {"target": 10, "weapon": "M1 GARAND", "months": 3},
            "kill_streak": {"target": 5, "months": 2},
            "quick_double": {"target": 2, "months": 3},
        }},
        "hllv": {"challenges": {"kill_streak": {"target": 8, "months": 1}}},
    }}))
    monkeypatch.setattr(module, "STATE_FILE", path)
    cog = BroadcastKillfeed(Mock())
    current = active_challenges(cog.awards["server_2"])
    assert "weapon_specialist" not in current
    assert current["kill_streak"] == {"target": 7, "months": 2}
    assert active_challenges(cog.awards["hllv"])["kill_streak"]["target"] == 8
    assert "5 seconds" in cog._status_text("server_2")
    assert "Weapon specialist" not in cog._status_text("server_2")
