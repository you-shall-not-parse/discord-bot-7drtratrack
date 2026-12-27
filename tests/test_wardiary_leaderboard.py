import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

import discord
import pytest

from cogs.wardiary import ALLOWED_ROLE_IDS, WAR_DIARY_FORUM_CHANNEL_ID, WarDiaryCog, _can_edit_member, _corrected_record
from cogs.frontline_web import FrontlineWeb
from discord.ext import commands
from war_diary_stats import clan_tag, leaderboard, parse_export, source_url


def match(**changes):
    return dict(thread_id=123, clan_name="7DR", opponent_clan_name="CROWS", match_date="20/08/26",
                map_name="Carentan", midpoint_name="TOWN CENTER", match_type="Competitive",
                played_as="Allies", allies_clan="7DR", axis_clan="CROWS", result="3-2",
                stats_link="https://stats.example.com/games/10", is_7dr_win=True, **changes)


def export(identity=10, players=None):
    return {"result": {"id": identity, "end": "2026-08-20", "player_stats": players or [
        {"player_id": "one", "player": "[7DR] Rat", "kills": 12, "kills_and_assists": 99, "deaths": 3, "time_seconds": 600},
        {"player_id": "two", "player": "[CROWS] Crow", "kills": 99, "deaths": 2, "time_seconds": 600},
    ]}}


def imported(link="https://stats.example.com/games/10", **changes):
    source = source_url(link)
    return source, {"rows": parse_export(export(), source), "updated_at": "2026-08-20T20:00:00+00:00", **changes}


def test_parser_uses_raw_kills_and_validates_finished_correct_match():
    source = source_url(match()["stats_link"])
    assert parse_export(export(), source)[0]["kills"] == 12
    for payload in (export(identity=11), {"result": {"id": 10, "end": None}}, {**export(), "rosterComplete": False}):
        with pytest.raises(ValueError):
            parse_export(payload, source)
    payload = export()
    payload["result"]["player_stats"].append(payload["result"]["player_stats"][0])
    with pytest.raises(ValueError):
        parse_export(payload, source)
    for value in (-1, True, "12"):
        payload = export()
        payload["result"]["player_stats"][0]["kills"] = value
        with pytest.raises(ValueError):
            parse_export(payload, source)


def test_links_normalize_crcon_legacy_and_reject_non_match_links():
    assert source_url("https://stats.example.com/games/10/charts") == source_url("https://stats.example.com/api/get_map_scoreboard?map_id=10")
    assert source_url("https://7dr-stats.hlladmin.com/games/10") == "https://7drstats.hllfrontline.com/api/get_map_scoreboard?map_id=10"
    with pytest.raises(ValueError):
        source_url("https://frostbite.bifrostgaming.com/hll/leaderboards/servers/abc/games/10")
    for link in ("http://127.0.0.1/games/10", "http://169.254.169.254/games/10", "https://user:pass@stats.example.com/games/10", "https://example.com", "https://bifroststats.com.evil/hll/match/543d32e8-5448-5013-9199-da2821df070b"):
        with pytest.raises(ValueError):
            source_url(link)


def test_leaderboard_clan_filter_stable_identity_ties_and_updated_name():
    source, saved = imported()
    second = source_url("https://stats.example.com/games/11")
    newest = {"rows": [dict(player_id="one", name="New name", kills=8, deaths=1, seconds=100),
                       dict(player_id="three", name="[7DR] Other", kills=20, deaths=0, seconds=100)],
              "updated_at": "2026-08-21T20:00:00+00:00"}
    records = [match(), {**match(), "thread_id": 124, "stats_link": "https://stats.example.com/games/11"}]
    board = leaderboard(records, {source: saved, second: newest})
    assert [row["rank"] for row in board["rows"]] == [1, 1]
    rat = next(row for row in board["rows"] if row["player_id"] == "one")
    assert (rat["name"], rat["kills"], rat["matches"], rat["kd"], rat["kills_per_minute"]) == ("New name", 20, 2, 5, 1.71)
    assert not any(row["player_id"] == "two" for row in board["rows"])
    assert next(row for row in board["rows"] if row["player_id"] == "three")["kd"] is None
    assert len(leaderboard([match()], {source: saved}, known_ids={"two"})["rows"]) == 2


def test_score_totals_and_missing_data():
    source, saved = imported()
    payload = export()
    player = payload["result"]["player_stats"][0]
    player.update(combat=386, offense=240, defense=1260, support=0, time_seconds=0)
    saved["rows"] = parse_export(payload, source)
    row = leaderboard([match()], {source: saved})["rows"][0]
    assert row["kills_per_minute"] is None
    assert (row["combat"], row["offense"], row["defense"], row["support"]) == (386, 240, 1260, 0)
    link = "https://stats.example.com/games/11"
    second = source_url(link)
    player.update(combat=100, offense=None, support=True, time_seconds=1200)
    payload["result"]["id"] = 11
    other = {**saved, "rows": parse_export(payload, second)}
    row = leaderboard([match(), {**match(), "stats_link": link}], {source: saved, second: other})["rows"][0]
    assert (row["combat"], row["offense"], row["defense"], row["support"]) == (486, 240, 2520, 0)
    assert row["score_matches"] == dict(combat=2, offense=1, defense=2, support=1)
    assert row["kills_per_minute"] == 1.2


def test_vehicles_and_monthly_explosives_use_separate_counts_and_mark_missing_data():
    records, imports = [], {}
    for game, vehicles in enumerate([3, 0, None, True, -1], 10):
        link = f"https://stats.example.com/games/{game}"
        records.append({**match(), "stats_link": link})
        source = source_url(link)
        payload = export(identity=game)
        payload["result"]["player_stats"][0].update(
            vehicle_kills=28, vehicles_destroyed=vehicles,
            weapons={"M24 Stielhandgranate": 2, "Mk2 Grenade": 1, "Mills Bomb": 1,
                     "RG-42 GRENADE": 1, "No.82 Grenade": 1, "Satchel": 1,
                     "SATCHEL CHARGE": 2, "BOMBING RUN": 2, "M1 GARAND W/ M7 RGL": 1})
        imports[source] = dict(updated_at="2026", rows=parse_export(payload, source))
    row = leaderboard(records, imports, year=2026, month=8)["rows"][0]
    assert row["vehicles_destroyed"] == 3
    assert row["score_matches"]["vehicles_destroyed"] == 2
    assert row["grenade_kills"] == 30 and row["satchel_kills"] == 15
    assert row["score_matches"]["grenade_kills"] == 5
    assert leaderboard(records[2:], imports)["rows"][0]["vehicles_destroyed"] is None


def test_weapons_rank_by_7dr_kills_and_limit_players_and_weapons():
    source = source_url(match()["stats_link"])
    players = [
        dict(player_id=str(i), player=f"[7DR] Player {i}", kills=40, deaths=3, time_seconds=600,
             weapons={"M1  Garand": i, " m1 garand ": 1, "MG42": 3, "MP40": 2,
                      "STG44": 2, "PIAT": 1, "THOMPSON": 1, "UNKNOWN": 4,
                      "invalid": -1, "bad": True, "other": "50"})
        for i in range(1, 7)
    ]
    players.append(dict(players[0], player_id="enemy", player="Opponent", weapons={"PIAT": 40}))
    rows = parse_export(export(players=players), source)
    board = leaderboard([match()], {source: dict(updated_at="2027", rows=rows)})
    assert board["weapon_kills"] == 81
    assert [w["name"] for w in board["top_weapons"]] == ["M1 GARAND", "MG42", "MP40", "STG44", "PIAT"]
    best = board["top_weapons"][0]
    assert best["kills"] == 27
    assert [p["kills"] for p in best["leaders"]] == [7, 6, 5, 4, 3]


def test_2027_uses_played_date_and_aggregates_weapons_across_matches():
    records, imports = [], {}
    for game, date in enumerate(["31/12/26", "01/01/27", "31/12/2027", "01/01/28", "invalid"], 10):
        link = f"https://stats.example.com/games/{game}"
        records.append({**match(), "stats_link": link, "match_date": date})
        payload = export(identity=game)
        payload["result"]["player_stats"][0].update(weapons={"MG42": 2}, combat=30, vehicles_destroyed=3)
        imports[source_url(link)] = dict(updated_at="2028-01-02", rows=parse_export(payload, source_url(link)))
    cog, _, _, _ = make_editor()
    cog._get_match_records = lambda: records
    cog._stats_imports = imports
    payload = FrontlineWeb._war_diary_payload(cog)
    annual = payload["leaderboard_2027"]
    assert annual["recorded"] == annual["imported"] == 2
    assert annual["rows"][0]["kills"] == 24
    assert annual["rows"][0]["combat"] == 60
    assert annual["rows"][0]["vehicles_destroyed"] == 6
    assert payload["kills_leaderboard"]["rows"][0]["vehicles_destroyed"] == 15
    assert annual["top_weapons"][0]["leaders"][0]["kills"] == 4
    assert payload["kills_leaderboard"]["weapon_kills"] == 10
    assert leaderboard(records, imports, year=2029)["top_weapons"] == []


def test_weapon_backfill_enriches_scored_archive_only_once():
    async def run():
        cog, _, _, _ = make_editor()
        link = "https://frostbite.bifrostgaming.com/hll/foy/4460b888-bcc1-544b-97f5-fe7c7dfd224b"
        cog._get_match_records()[0]["stats_link"] = link
        old = dict(player_id="one", name="[7DR] Rat", kills=5, deaths=1, seconds=60,
                   combat=54, offense=0, defense=4, support=2)
        source = link + "/crcon"
        cog._stats_imports = {source: dict(rows=[old], updated_at="2026", attempted_at="2026-01-01T00:00:00+00:00",
                                           attempted_source=source_url(link), score_attempted=True)}
        new = dict(old, combat=99, kills=10, weapons={"MG42": 4})
        with patch("war_diary_stats.fetch_export", new=AsyncMock(return_value=[new])) as fetch, patch("cogs.wardiary.atomic_json_dump"):
            await cog.import_match_stats()
            await cog.import_match_stats()
            fetch.assert_awaited_once()
        assert cog._stats_imports[source]["rows"] == [{**old, "weapons": {"MG42": 4}}]
    asyncio.run(run())


def test_bifrost_exports_backfill_and_never_count_twice():
    from war_diary_stats import sources
    from deploy.check_7dr import audit_matches
    mid = "543d32e8-5448-5013-9199-da2821df070b"
    link = f"https://frostbite.bifrostgaming.com/hll/foy/{mid}"
    record = {**match(), "stats_link": link}
    cache = {link + "/crcon": imported()[1]}
    assert sources([record]) == {f"https://bifroststats.com/hll/foy/{mid}/crcon": [record]}
    alternate = {**record, "stats_link": f"https://bifroststats.com/hll/FOY/{mid}/crcon/?view=all"}
    assert leaderboard([record, alternate], {})["duplicate_links"] == 2
    assert leaderboard([alternate], cache)["imported"] == 1
    assert leaderboard([record], cache)["rows"][0]["kills"] == 12
    assert leaderboard([record, {**record, "stats_link": link + "/crcon"}], cache)["imported"] == 0
    assert leaderboard([match()], cache)["imported"] == 0
    audit_matches([record], cache, {mid: 2772})


def test_duplicate_links_not_counted_and_corrections_remove_old_totals():
    source, saved = imported(error="HTTP 503")
    assert leaderboard([match()], {source: saved})["stale"] == 1
    duplicate = leaderboard([match(), {**match(), "thread_id": 124}], {source: saved})
    assert (duplicate["imported"], duplicate["duplicate_links"], duplicate["rows"]) == (0, 2, [])
    changed = {**match(), "stats_link": "https://stats.example.com/games/11"}
    assert leaderboard([changed], {source: saved})["rows"] == []
    assert leaderboard([], {source: saved})["rows"] == []
    coverage = leaderboard([{**match(), "stats_link": None}, {**match(), "stats_link": "https://example.com/server"}, match()], {})
    assert (coverage["missing_links"], coverage["unsupported_links"], coverage["pending"]) == (1, 1, 1)


def test_corrected_record_recalculates_result_and_sides_without_mutating_original():
    original = match()
    updated = _corrected_record(original, {"result": "1:4", "played_as": "Axis", "stats_link": None, "opponent_clan_name": " TAFF "})
    assert (updated["result"], updated["is_7dr_win"], updated["allies_clan"], updated["axis_clan"], updated["stats_link"]) == ("1-4", False, "TAFF", "7DR", None)
    assert original["result"] == "3-2"
    for changes in ({"match_date": "31/02/26"}, {"result": "7-1"}, {"played_as": "Unknown"}, {"map_name": "Unknown"}, {"stats_link": "file:///secret"}):
        with pytest.raises(ValueError):
            _corrected_record(original, changes)


def test_edit_permissions_require_staff_or_configured_diary_role():
    def member(admin=False, manage=False, roles=()):
        return SimpleNamespace(guild_permissions=SimpleNamespace(administrator=admin, manage_guild=manage), roles=[SimpleNamespace(id=value) for value in roles])
    assert not _can_edit_member(member())
    assert _can_edit_member(member(admin=True))
    assert _can_edit_member(member(manage=True))
    assert _can_edit_member(member(roles=[ALLOWED_ROLE_IDS[0]]))


def make_editor():
    cog = object.__new__(WarDiaryCog)
    cog._state = {"match_threads": [match()]}
    cog._match_lock = asyncio.Lock()
    cog._hydrate_export_record = AsyncMock(return_value=False)
    cog._render_result_image = MagicMock(return_value=(b"image", ".png"))
    cog._save_state = MagicMock(return_value=True)
    cog._get_or_create_forum_tag = AsyncMock(return_value=None)
    cog.bot = SimpleNamespace(frontline_web=SimpleNamespace(_dashboard_cache=(10, b"old")))
    original = discord.Embed()
    original.add_field(name="Submitted by", value="<@321>")
    starter = SimpleNamespace(embeds=[original], edit=AsyncMock())
    thread = SimpleNamespace(id=123, parent_id=WAR_DIARY_FORUM_CHANNEL_ID, guild=SimpleNamespace(id=1),
                             parent=SimpleNamespace(), archived=False, locked=False, name="Old title", applied_tags=[],
                             mention="<#123>", fetch_message=AsyncMock(return_value=starter), edit=AsyncMock())
    cog._get_thread = AsyncMock(return_value=thread)
    interaction = SimpleNamespace(guild=thread.guild, user=SimpleNamespace(id=456, display_name="Editor", mention="<@456>"))
    return cog, interaction, thread, starter


def test_edit_updates_saved_entry_post_image_content_and_website_cache():
    async def run():
        cog, interaction, thread, starter = make_editor()
        message = await cog._edit_entry(interaction, 123, {"result": "0-5", "map_name": "Foy", "midpoint_name": "WEST BEND", "played_as": "Axis"})
        record = cog._get_match_records()[0]
        assert (record["result"], record["axis_clan"], record["map_name"], record["edited_by"]) == ("0-5", "7DR", "Foy", 456)
        embed = starter.edit.call_args.kwargs["embed"]
        assert embed.fields[0].value == "<@321>"
        assert "0-5" in embed.description and "WEST BEND" in embed.description
        assert starter.edit.call_args.kwargs["attachments"][0].filename == "wardiary_0_5.png"
        assert cog.bot.frontline_web._dashboard_cache == (0, None)
        cog._save_state.assert_called_once()
        assert "Corrected" in message
    asyncio.run(run())


def test_edit_prevents_duplicate_match_and_wrong_forum():
    async def run():
        cog, interaction, thread, starter = make_editor()
        cog._state["match_threads"].append({**match(), "thread_id": 456, "opponent_clan_name": "TAFF"})
        with pytest.raises(ValueError, match="Another entry"):
            await cog._edit_entry(interaction, 123, {"opponent_clan_name": "TAFF"})
        starter.edit.assert_not_awaited()
        thread.parent_id = 999
        with pytest.raises(ValueError, match="War Diary forum"):
            await cog._edit_entry(interaction, 123, {"result": "0-5"})
    asyncio.run(run())


def test_failed_post_edit_keeps_record_and_restores_title():
    async def run():
        cog, interaction, thread, starter = make_editor()
        starter.edit.side_effect = RuntimeError("failed edit")
        with pytest.raises(RuntimeError):
            await cog._edit_entry(interaction, 123, {"result": "0-5"})
        assert cog._get_match_records()[0]["result"] == "3-2"
        assert thread.edit.call_args == call(name="Old title", applied_tags=[])
        cog._save_state.assert_not_called()
    asyncio.run(run())


def test_archived_entry_is_rearchived_after_correction():
    async def run():
        cog, interaction, thread, starter = make_editor()
        thread.archived, thread.locked = True, True
        await cog._edit_entry(interaction, 123, {"result": "0-5"})
        assert thread.edit.call_args_list[0] == call(archived=False, locked=False)
        assert thread.edit.call_args_list[-1] == call(archived=True, locked=True)
    asyncio.run(run())


def test_slash_edit_requires_authorisation_and_passes_only_requested_fields():
    async def run():
        cog = object.__new__(WarDiaryCog)
        cog._edit_entry = AsyncMock(return_value="Corrected")
        user = MagicMock(spec=discord.Member)
        user.guild_permissions = SimpleNamespace(administrator=False, manage_guild=False)
        user.roles = []
        interaction = SimpleNamespace(user=user, channel_id=123, guild_id=1,
                                      response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        await WarDiaryCog.wardiary_edit.callback(cog, interaction, result="0-5")
        cog._edit_entry.assert_not_awaited()
        user.guild_permissions.manage_guild = True
        await WarDiaryCog.wardiary_edit.callback(cog, interaction, entry="https://discord.com/channels/1/123", result="0-5")
        cog._edit_entry.assert_awaited_once_with(interaction, 123, {"result": "0-5"})
        cog._edit_entry.reset_mock()
        await WarDiaryCog.wardiary_edit.callback(cog, interaction, entry="https://discord.com/channels/999/123", result="0-5")
        cog._edit_entry.assert_not_awaited()
    asyncio.run(run())


def test_unreadable_archive_is_never_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "wardiary_stats_state.json"
    path.write_text("{")
    monkeypatch.setattr("cogs.wardiary.STATS_STATE_PATH", path)
    monkeypatch.setattr(WarDiaryCog, "_load_state", lambda self: {"match_threads": [match()]})
    cog = WarDiaryCog(SimpleNamespace())
    with patch("war_diary_stats.fetch_export", new=AsyncMock()) as fetch:
        asyncio.run(cog.import_match_stats())
        fetch.assert_not_awaited()
    assert path.read_text() == "{"


def test_migrated_games_share_cache_and_duplicate_detection():
    from war_diary_stats import MIGRATED_GAMES, sources

    assert len(set(MIGRATED_GAMES.values())) == len(MIGRATED_GAMES) == 15
    for mid, game in MIGRATED_GAMES.items():
        legacy = f"https://frostbite.bifrostgaming.com/hll/foy/{mid}"
        direct = f"https://7drstats.hllfrontline.com/games/{game}"
        assert source_url(legacy) == source_url(direct)
        old = {**match(), "stats_link": legacy}
        new = {**match(), "stats_link": direct}
        cache = {legacy + "/crcon": imported()[1]}
        assert sources([new], cached_imports=cache) == {legacy + "/crcon": [new]}
        assert leaderboard([new], cache)["imported"] == 1
        assert leaderboard([old], {source_url(direct): imported()[1]})["imported"] == 1
        for records in ([old, new], [new, old]):
            board = leaderboard(records, cache)
            assert board["duplicate_links"] == 2 and not board["rows"]


@pytest.mark.parametrize("mid, target", [
    ("4460b888-bcc1-544b-97f5-fe7c7dfd224b", "https://7drstats.hllfrontline.com/api/get_map_scoreboard?map_id=2812"),
    ("0f077599-da55-59e5-baaf-f02bda4f39f4", "https://bifroststats.com/hll/carentan_warfare/0f077599-da55-59e5-baaf-f02bda4f39f4/crcon"),
])
def test_redirected_archive_retries_immediately_then_preserves_totals(mid, target):
    from cogs.wardiary import _utcnow

    async def run():
        cog, _, _, _ = make_editor()
        link = f"https://frostbite.bifrostgaming.com/hll/carentan_warfare/{mid}"
        cog._get_match_records()[0]["stats_link"] = link
        source = link + "/crcon"
        old = dict(player_id="one", name="[7DR] Rat", kills=12, deaths=3, seconds=600, combat=15)
        now = _utcnow().isoformat()
        cog._stats_imports = {source: dict(rows=[old], updated_at=now, attempted_at=now,
                                         score_attempted=True, error="Stats server returned HTTP 301")}
        recovered = [dict(player_id="ONE", kills=99, combat=100, offense=0, defense=80, support=12)]
        with patch("war_diary_stats.fetch_export", new=AsyncMock(side_effect=[ValueError("offline"), recovered])) as fetch, patch("cogs.wardiary.atomic_json_dump"):
            await cog.import_match_stats()
            await cog.import_match_stats()
            fetch.assert_awaited_once()
            assert fetch.await_args.args[1] == target
            assert cog._stats_imports[source]["rows"] == [old]
            cog._stats_imports[source]["attempted_at"] = "2020-01-01T00:00:00+00:00"
            await cog.import_match_stats()
            assert fetch.await_count == 2
            assert cog._stats_imports[source]["rows"] == [{**old, "offense": 0, "defense": 80, "support": 12}]
            assert cog._stats_imports[source]["error"] is None

    asyncio.run(run())


def test_bifrost_worker_backfills_saved_match_and_keeps_it_offline(tmp_path, monkeypatch):
    path = tmp_path / "wardiary_stats_state.json"
    monkeypatch.setattr("cogs.wardiary.STATS_STATE_PATH", path)
    mid = "543d32e8-5448-5013-9199-da2821df070b"
    link = f"https://bifroststats.com/hll/PHL_L_1944_Warfare/{mid}"
    source = link + "/crcon"
    assert source_url(link + "?share=1") == source_url(source + "/") == source
    rows = parse_export(export(identity=mid), source)
    with pytest.raises(ValueError):
        parse_export(export(identity=10), source)

    async def run():
        cog, _, _, _ = make_editor()
        cog._get_match_records()[0]["stats_link"] = link
        cog._stats_imports = {}
        with patch("war_diary_stats.fetch_export", new=AsyncMock(return_value=rows)) as fetch:
            await cog.import_match_stats()
            assert fetch.await_args.args[1] == source
            cog._stats_imports = json.loads(path.read_text())
            cog._stats_imports[source]["attempted_at"] = "2020-01-01T00:00:00+00:00"
            await cog.import_match_stats()
            fetch.assert_awaited_once()
        board = FrontlineWeb._war_diary_payload(cog)["kills_leaderboard"]
        assert board["imported"] == 1
        assert board["rows"][0]["kills"] == 12
        # Simulate a pre-score archive and a source with a changed roster.
        saved = cog._stats_imports[source]
        saved["rows"] = [dict(player_id="one", name="[7DR] Rat", kills=5, deaths=2, seconds=300)]
        rows[0].update(combat=123, offense=12, defense=30, support=0)
        with patch("war_diary_stats.fetch_export", new=AsyncMock(side_effect=ValueError("offline"))) as fetch:
            await cog.import_match_stats()
            await cog.import_match_stats()
            fetch.assert_awaited_once()
        assert cog._stats_imports[source]["rows"] == saved["rows"]
        cog._stats_imports[source]["attempted_at"] = "2020-01-01T00:00:00+00:00"
        with patch("war_diary_stats.fetch_export", new=AsyncMock(return_value=rows)) as fetch:
            await cog.import_match_stats()
            cog._stats_imports[source]["attempted_at"] = "2020-01-01T00:00:00+00:00"
            await cog.import_match_stats()
            fetch.assert_awaited_once()
        assert cog._stats_imports[source]["rows"] == [
            {**saved["rows"][0], "combat": 123, "offense": 12, "defense": 30, "support": 0}
        ]

    asyncio.run(run())


def test_import_worker_caches_success_and_preserves_last_success_after_failure():
    async def run():
        cog, _, _, _ = make_editor()
        cog._stats_imports = {}
        source = source_url(match()["stats_link"])
        with patch("war_diary_stats.fetch_export", new=AsyncMock(return_value=parse_export(export(), source))) as fetch, patch("cogs.wardiary.atomic_json_dump"):
            await cog.import_match_stats()
            await cog.import_match_stats()
            assert fetch.await_count == 1
        cog._stats_imports[source]["attempted_at"] = "2020-01-01T00:00:00+00:00"
        with patch("war_diary_stats.fetch_export", new=AsyncMock(side_effect=ValueError("HTTP 503"))), patch("cogs.wardiary.atomic_json_dump"):
            await cog.import_match_stats()
        assert cog._stats_imports[source]["error"] == "HTTP 503"
        assert leaderboard(cog._get_match_records(), cog._stats_imports)["rows"][0]["kills"] == 12
        assert leaderboard(cog._get_match_records(), cog._stats_imports)["stale"] == 1
    asyncio.run(run())


def test_slash_leaderboard_has_pagination_and_coverage():
    async def run():
        cog = object.__new__(WarDiaryCog)
        source, saved = imported()
        cog.get_kills_leaderboard = lambda: leaderboard([match()], {source: saved})
        interaction = SimpleNamespace(response=SimpleNamespace(send_message=AsyncMock()))
        await WarDiaryCog.wardiary_leaderboard.callback(cog, interaction)
        embed = interaction.response.send_message.call_args.kwargs["embed"]
        assert "12 kills" in embed.description and "1/1 matches imported" in embed.footer.text
    asyncio.run(run())


def test_saved_matches_use_only_basic_trained_or_clan_tags(tmp_path, monkeypatch):
    from config import MAIN_GUILD_ID

    mapping = tmp_path / "clan_t17_map.json"
    monkeypatch.setattr("clan_t17_lookup.CLAN_T17_MAP_FILE", str(mapping))
    cog, _, _, _ = make_editor()
    source, saved = imported()
    saved["rows"] = [saved["rows"][0]] + [
        dict(player_id=pid, name=pid, kills=5, deaths=1, seconds=60)
        for pid in ("trained", "brigade", "both", "other", "guest")
    ]
    cog._stats_imports = {source: saved}
    assert [r["player_id"] for r in cog.get_kills_leaderboard()["rows"]] == ["one"]

    def member(pid, role, guild=MAIN_GUILD_ID):
        return dict(t17_id=pid, role_name=role, guild_id=guild)

    mapping.write_text(json.dumps({"resolved_members": {
        "a": member("trained", "Basic Trained"),
        "b": member("brigade", "131st Infantry Brigade"),
        "c": member("both", "Basic Trained"),
        "d": member("both", "131st Infantry Brigade"),
        "e": member("other", "Basic Trained", MAIN_GUILD_ID + 1),
        "f": member("guest", "Guest"),
    }}))
    board = cog.get_kills_leaderboard()
    assert {r["player_id"]: r["kills"] for r in board["rows"]} == {
        "one": 12, "trained": 5, "both": 5,
    }
    assert FrontlineWeb._war_diary_payload(cog)["kills_leaderboard"] == board


def test_website_war_diary_includes_the_same_cached_leaderboard():
    cog, _, _, _ = make_editor()
    source, saved = imported()
    cog.get_kills_leaderboard = lambda **kw: leaderboard(cog._get_match_records(), {source: saved}, **kw)
    payload = FrontlineWeb._war_diary_payload(cog)
    assert payload["kills_leaderboard"]["rows"][0]["kills"] == 12
    assert payload["kills_leaderboard"]["imported"] == 1
    assert FrontlineWeb._war_diary_payload(None)["kills_leaderboard"]["rows"] == []


def test_new_slash_commands_register_and_stats_worker_stops_on_unload():
    async def run():
        async with commands.Bot(command_prefix="!", intents=discord.Intents.none()) as bot:
            with patch.object(WarDiaryCog, "_load_state", return_value={}):
                cog = WarDiaryCog(bot)
            await bot.add_cog(cog)
            serialized = {command.name: command.to_dict(bot.tree) for command in bot.tree.get_commands()}
            assert "wardiary_leaderboard" in serialized
            assert not {"myprogress", "myrating", "rating"}.intersection(serialized)
            from config import MAIN_GUILD_ID
            assert not {"myprogress", "myrating", "rating"}.intersection(
                command.name for command in bot.tree.get_commands(guild=discord.Object(id=MAIN_GUILD_ID))
            )
            poster = bot.tree.get_command("diaryboard", guild=discord.Object(id=MAIN_GUILD_ID))
            assert poster.to_dict(bot.tree)["options"][0]["autocomplete"] is True
            options = serialized["wardiary_edit"]["options"]
            assert {"entry", "stats_link", "clear_stats_link", "result", "played_as"}.issubset({option["name"] for option in options})
            task = cog.import_match_stats.get_task()
            monthly = cog.post_monthly_diaryboard.get_task()
            ratings = cog.capture_ratings.get_task()
            await bot.remove_cog("WarDiaryCog")
            await asyncio.gather(task, monthly, ratings, return_exceptions=True)
            assert not cog.import_match_stats.is_running()
            assert not cog.post_monthly_diaryboard.is_running()
            assert not cog.capture_ratings.is_running()
    asyncio.run(run())
