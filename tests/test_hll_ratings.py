import asyncio
import io
import json
import sqlite3
from datetime import date, datetime, time, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image, ImageChops

import hll_ratings as ratings
from cogs.frontline_web import FrontlineWeb
from cogs.my_progress import ProgressView
from cogs.wardiary import WarDiaryCog
from config.common import MAIN_GUILD_ID, PROJECT_ROOT
from diary_board import RATING_PANELS, rating_rankings, render_ratings_poster


@pytest.fixture(autouse=True)
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(ratings, "DB_PATH", tmp_path / "ratings.db")


def api_player(pid, **changes):
    return dict({
        "externalId": pid, "name": "API name", "overallRating": 1350, "skillTier": "Gold",
        "hasSkillRating": True, "winImpact": 75, "infantryKillElo": 1200,
        "infantryKillEloRank": 202, "infantryKillEloDelta14Days": -42,
        "infantryKillEloStatus": "ranked", "lastSeen": "2026-12-01T17:05:04Z",
    }, **changes)


def player(pid="one", **changes):
    return ratings._parse_player(api_player(pid, **changes), pid, "Pte " + pid)


def save(day, *players):
    ratings.save_snapshot(datetime.fromisoformat(day + "T22:00:00+00:00"), list(players))


def test_only_linked_basic_trained_in_main_guild(tmp_path, monkeypatch):
    filename = tmp_path / "clan_t17_map.json"
    monkeypatch.setattr("clan_t17_lookup.CLAN_T17_MAP_FILE", filename)
    base = dict(guild_id=MAIN_GUILD_ID, user_id=30, role_name="Basic Trained", display_name="Sgt Fox#100", t17_id="ABC")
    filename.write_text(json.dumps({"resolved_members": {
        "ok": base, "duplicate": dict(base, t17_id="abc"), "unknown": dict(base, t17_id=None),
        "other": dict(base, t17_id="other", guild_id=0), "guest": dict(base, t17_id="guest", role_name="Guest")
    }}))
    assert ratings.roster() == {"abc": "Sgt Fox"}
    save("2026-12-10", player("abc"))
    assert ratings.member_rating(30)["player"] == ratings.player_key("abc")
    assert ratings.member_rating(31) is None


def test_api_named_groups_match_ids_not_response_order():
    members = {str(i): f"Player {i}" for i in range(1001)}

    def post(url, *, headers, json, allow_redirects):
        assert url == "https://hllrecords.com/api/balance" and not allow_redirects
        assert headers["X-HLLRecords-Bot-Detection"] == "bypass"
        assert headers["User-Agent"] == "7DR-HLLFrontline/1.0 (+https://hllfrontline.com)"
        assert headers["Accept"] == "application/json"
        assert 1 <= len(json["rosters"]) <= 10
        answer = {}
        for name, group in json["rosters"].items():
            assert group["allies"] == group["axis"] == []
            assert 1 <= len(group["unknown"]) <= 100
            assert set(group["unknown"]) <= members.keys()
            answer[name] = {"unknown": [api_player(pid) for pid in reversed(group["unknown"])]}
        response = MagicMock()
        response.__aenter__.return_value = SimpleNamespace(status=200, json=AsyncMock(return_value={"rosters": answer}))
        return response

    session = MagicMock()
    session.post.side_effect = post
    with patch("hll_ratings.asyncio.sleep", new=AsyncMock()) as pause:
        result = asyncio.run(ratings.fetch_ratings(session, members))
    assert session.post.call_count == 2
    pause.assert_awaited_once()
    assert len(result) == 1001
    assert result[0]["name"] == "Player 99"
    assert result[0]["player"] == ratings.player_key("99")
    assert result[0]["delta14"] == -42
    assert "externalId" not in result[0]


@pytest.mark.parametrize("status,players", [(403, []), (429, []), (200, []),
                                            (200, [api_player("wrong")]), (200, [api_player("1")] * 2)])
def test_failure_does_not_replace_saved_snapshot(status, players):
    save("2026-12-03", player())
    response = MagicMock()
    response.__aenter__.return_value = SimpleNamespace(status=status, json=AsyncMock(
        return_value={"rosters": {"group0": {"unknown": players}}}))
    session = MagicMock()
    session.post.return_value = response
    with pytest.raises(ValueError):
        asyncio.run(ratings.fetch_ratings(session, {"1": "Fox"}))
    assert ratings.standings()["day"] == "2026-12-03"


def test_calendar_month_boundaries_names_and_positive_gains():
    save("2026-11-25", player(overallRating=3))
    save("2026-11-30", player())
    save("2026-12-07", player(overallRating=1400), player("two"))
    save("2026-12-31", player(overallRating=1480, infantryKillElo=1300, infantryKillEloRank=91),
         player("two", overallRating=1340, infantryKillEloRank=205))
    save("2027-01-01", player(overallRating=9000))
    board = ratings.standings(date(2026, 12, 1))
    assert board["day"] == "2026-12-31" and board["baseline"] == "2026-11-30"
    first, second = board["rows"]
    assert first["hscore_gain"] == 130 and first["elo_gain"] == 100 and first["rank_gain"] == 111
    assert first["delta14"] == -42 and first["clan_rank"] == 1
    assert second["hscore_gain"] == -10 and second["rank_gain"] == -3
    leaders = rating_rankings(board["rows"])
    assert leaders["rank"][0] == ("Pte one", "#91")
    assert leaders["rank_gain"] == [("Pte one", "+111")]
    assert leaders["hscore_gain"] == [("Pte one", "+130")]
    assert ratings.standings(date(2026, 10, 1))["rows"] == []
    assert ratings.standings()["rows"][0]["hscore_gain"] == 7520
    assert len(ratings.history(first["player"])) == 5


def test_snapshot_fallback_unrated_and_clan_average():
    unrated = player("two", hasSkillRating=False, infantryKillEloStatus=None, winImpact=1000)
    save("2026-12-23", player(), unrated)
    assert all(row["rank_gain"] is None for row in ratings.standings()["rows"])
    save("2026-12-28", player(overallRating=1550), unrated)
    first, second = ratings.standings()["rows"]
    assert first["hscore_gain"] == 200
    for field in ("hscore", "impact", "elo", "rank", "delta14", "hscore_gain", "clan_rank"):
        assert second[field] is None
    assert ratings.history("clan")[-1]["hscore"] == 1550
    assert ratings.history("clan")[-1]["rated"] == 1
    assert rating_rankings([first, second])["impact"] == [("Pte one", "75")]


def test_uk_day_replacement_and_atomic_rollback():
    morning = datetime(2027, 6, 30, 23, 10, tzinfo=timezone.utc)
    ratings.save_snapshot(morning, [player()])
    assert ratings.standings()["day"] == "2027-07-01"
    save("2027-07-01", player(overallRating=1600, lastSeen="2027-07-01T12:00:00Z"))
    with pytest.raises(sqlite3.IntegrityError):
        save("2027-07-01", player(), player())
    assert len(ratings.history("clan")) == 1
    assert ratings.standings()["rows"][0]["hscore"] == 1600


def test_poster_uses_seven_sections_and_caps_each_at_five():
    save("2026-12-05", *(player(str(i)) for i in range(7)))
    save("2026-12-23", *(player(str(i), overallRating=1500+i, infantryKillEloRank=99-i,
                               infantryKillElo=1222+i) for i in range(7)))
    board = ratings.standings()
    assert all(len(panel) == 5 for panel in rating_rankings(board["rows"]).values())
    poster = render_ratings_poster(date(2026, 12, 1), board)
    with Image.open(io.BytesIO(poster)) as rendered, Image.open(
        PROJECT_ROOT / "data" / "Page 2 Awards and Climbing Ranks.png"
    ) as source:
        diff = ImageChops.difference(rendered, source.convert("RGB"))
        assert diff.crop((360, 144, 615, 187)).getbbox()
        assert not diff.crop((0, 245, 1024, 360)).getbbox()
        for start, end, centre, lines in RATING_PANELS.values():
            for y in lines:
                assert diff.crop((start, y - 10, end, y + 10)).getbbox()
                assert diff.crop((centre - 50, y - 10, centre + 50, y + 10)).getbbox()


def test_ratings_web_endpoint_serves_only_saved_data():
    cog = SimpleNamespace(ratings_error="HLL Records returned HTTP 403")
    web = object.__new__(FrontlineWeb)
    web.bot = SimpleNamespace(get_cog=lambda name: cog)
    save("2026-12-17", ratings._parse_player(api_player("secret-id"), "secret-id", "Pte Test"))

    def call(**query):
        return asyncio.run(web.hll_ratings(SimpleNamespace(query=query)))

    with patch("hll_ratings.datetime", wraps=datetime) as clock:
        clock.now.return_value = datetime(2026, 12, 27, tzinfo=ratings.UK)
        result = call()
    assert result.status == 200 and "secret-id" not in result.text
    payload = json.loads(result.text)
    assert "403" in payload["warning"]
    history = json.loads(call(player=payload["rows"][0]["player"]).text)["history"]
    assert history[0]["hscore"] == 1350
    assert call(player="invalid").status == 400


def test_active_leaderboard_uses_uk_calendar_months_and_retains_history():
    assert ratings.activity_cutoff(date(2028, 4, 30)) == date(2028, 2, 29)
    assert ratings.activity_cutoff(date(2027, 1, 31)) == date(2026, 11, 30)
    save("2026-12-27", player("active", lastSeen="2026-10-27T00:00:00Z"),
         player("older", overallRating=1700, lastSeen="2026-10-26T23:59:59Z"),
         player("missing", overallRating=1800, lastSeen=None), player("bad", lastSeen="invalid"))
    with patch("hll_ratings.datetime", wraps=datetime) as clock:
        clock.now.return_value = datetime(2026, 12, 27, tzinfo=ratings.UK)
        board = ratings.standings(active_only=True)
        assert [(r["name"], r["clan_rank"]) for r in board["rows"]] == [("Pte active", 1)]
        clock.now.return_value = datetime(2026, 12, 28, tzinfo=ratings.UK)
        assert ratings.standings(active_only=True)["rows"] == []
    assert ratings.history("clan")[0]["rated"] == 1
    assert ratings.history(ratings.player_key("older"))[0]["clan_rank"] is None
    assert ratings.history(ratings.player_key("active"))[0]["clan_rank"] == 1
    assert len(ratings.standings()["rows"]) == 4


def test_only_one_daily_refresh_at_2350_uk_even_on_restart():
    assert WarDiaryCog.capture_ratings.time == [time(23, 50, tzinfo=ratings.UK)]
    with patch("hll_ratings.datetime", wraps=datetime) as clock, patch(
        "hll_ratings.roster", return_value={"one": "Pte one"}
    ) as roster, patch("hll_ratings.fetch_ratings", new=AsyncMock(return_value=[player()])) as fetch:
        clock.now.return_value = datetime(2026, 12, 31, 23, 49, tzinfo=ratings.UK)
        assert not asyncio.run(ratings.refresh())
        roster.assert_not_called()
        clock.now.return_value = datetime(2026, 12, 31, 23, 50, tzinfo=ratings.UK)
        assert asyncio.run(ratings.refresh())
        clock.now.return_value = datetime(2026, 12, 31, 23, 59, tzinfo=ratings.UK)
        assert not asyncio.run(ratings.refresh())
        clock.now.return_value = datetime(2027, 1, 1, 0, 0, tzinfo=ratings.UK)
        assert not asyncio.run(ratings.refresh())
        fetch.assert_awaited_once()
    assert len(ratings.history("clan")) == 1
    assert ratings.standings()["day"] == "2026-12-31"


def test_failed_request_waits_for_next_uk_close_and_keeps_previous_data():
    save("2027-06-29", player())
    with patch("hll_ratings.datetime", wraps=datetime) as clock, patch(
        "hll_ratings.roster", return_value={"one": "Pte one"}
    ), patch("hll_ratings.fetch_ratings", new=AsyncMock(side_effect=[
        ValueError("HLL Records returned HTTP 403"), [player(overallRating=1600)]
    ])) as fetch:
        clock.now.return_value = datetime(2027, 6, 29, 23, 50, tzinfo=ratings.UK)
        assert not asyncio.run(ratings.refresh())  # Already saved by the previous schedule.
        clock.now.return_value = datetime(2027, 6, 30, 23, 50, tzinfo=ratings.UK)
        with pytest.raises(ValueError, match="HTTP 403"):
            asyncio.run(ratings.refresh())
        clock.now.return_value = datetime(2027, 6, 30, 23, 55, tzinfo=ratings.UK)
        assert not asyncio.run(ratings.refresh())
        assert ratings.standings()["day"] == "2027-06-29"
        fetch.assert_awaited_once()
        clock.now.return_value = datetime(2027, 7, 1, 23, 53, tzinfo=ratings.UK)
        assert asyncio.run(ratings.refresh())  # Late start on the next day.
        assert fetch.await_count == 2
    assert ratings.standings(date(2027, 6, 1))["day"] == "2027-06-29"
    assert ratings.standings()["rows"][0]["hscore"] == 1600


@pytest.mark.parametrize("failure", [False, True])
def test_manual_refresh_shares_daily_attempt_with_scheduler(failure):
    cog = object.__new__(WarDiaryCog)
    interaction = SimpleNamespace(guild_id=MAIN_GUILD_ID, permissions=SimpleNamespace(administrator=True),
                                  response=AsyncMock(), followup=AsyncMock())
    fetch = AsyncMock(return_value=[player()])
    if failure:
        fetch.side_effect = ValueError("HLL Records returned HTTP 403")
    with patch("hll_ratings.datetime", wraps=datetime) as clock, patch(
        "cogs.wardiary.datetime", clock
    ), patch("hll_ratings.roster", return_value={"one": "Pte one"}), patch("hll_ratings.fetch_ratings", fetch):
        clock.now.return_value = datetime(2026, 12, 27, 14, tzinfo=ratings.UK)
        asyncio.run(WarDiaryCog.refreshratings.callback(cog, interaction))
        reply = interaction.followup.send.await_args
        assert reply.kwargs["ephemeral"]
        assert ("403" if failure else "1 with H-Scores") in reply.args[0]
        asyncio.run(WarDiaryCog.refreshratings.callback(cog, interaction))
        assert ("already started or failed" if failure else "Already saved") in interaction.followup.send.await_args.args[0]
        clock.now.return_value = datetime(2026, 12, 27, 23, 50, tzinfo=ratings.UK)
        asyncio.run(cog.capture_ratings())
        fetch.assert_awaited_once()
    assert ratings.standings()["day"] == (None if failure else "2026-12-27")


@pytest.mark.parametrize("guild,admin", [(MAIN_GUILD_ID, False), (0, True)])
def test_manual_refresh_requires_main_guild_admin(guild, admin):
    cog = object.__new__(WarDiaryCog)
    interaction = SimpleNamespace(guild_id=guild, permissions=SimpleNamespace(administrator=admin), response=AsyncMock())
    with patch("hll_ratings.refresh") as refresh:
        asyncio.run(WarDiaryCog.refreshratings.callback(cog, interaction))
        refresh.assert_not_called()
    assert interaction.response.send_message.await_args.kwargs["ephemeral"]


def test_january_delivery_selects_december_ratings():
    cog = object.__new__(WarDiaryCog)
    save("2026-12-01", player())
    save("2026-12-31", player(overallRating=1600))
    save("2027-01-01", player(overallRating=1900))
    send = AsyncMock()
    board = {"rows": [], "imported": 3, "recorded": 3}
    with patch("cogs.wardiary.render_poster", return_value=b"page1"), patch(
        "cogs.wardiary.render_ratings_poster", return_value=b"page2"
    ) as render:
        asyncio.run(cog._send_diaryboard(date(2026, 12, 1), board, send, page3=False))
    assert render.call_args.args[1]["rows"][0]["hscore_gain"] == 250
    assert "2026-12-31" in send.await_args.kwargs["content"]
    assert len(send.await_args.kwargs["files"]) == 2


def test_daily_clan_rank_matches_standings_including_ties_and_unrated():
    save("2026-12-16", player(), player("two"), player("three", overallRating=1200))
    save("2026-12-17", player(overallRating=1400), player("two", hasSkillRating=False), player("three"))
    for pid, expected in [("one", [1, 1]), ("two", [1, None]), ("three", [3, 2])]:
        key = ratings.player_key(pid)
        assert [r["clan_rank"] for r in ratings.history(key)] == expected
        assert next(r["clan_rank"] for r in ratings.standings()["rows"] if r["player"] == key) == expected[-1]


def test_rat_tiers_in_existing_snapshots_and_global_scale():
    labels = ["Support Rat", "Scrapper Rat", "Hunter Rat", "Cutthroat Rat"]
    raw = ["Average", "capable", "SKILLED", "Highly Skilled", "highly_skilled", "unknown"]
    save("2026-12-17", *(player(str(i), skillTier=tier) for i, tier in enumerate(raw)))
    rows = ratings.standings()["rows"]
    assert [r["tier"] for r in rows] == labels + ["Cutthroat Rat", ""]
    assert [r["tier_order"] for r in rows] == [1, 2, 3, 4, 4, None]
    html = (PROJECT_ROOT / "liberationapp/frontend/index.html").read_text(encoding="utf8")
    section = html.split('id="global-ratings"', 1)[1].split("</section>", 1)[0]
    assert [section.index(label) for label in labels] == sorted(section.index(label) for label in labels)
    assert not any(tier.lower() in section.lower() for tier in raw[:4])
    assert "Win ELO" in section and "armour" in section


def test_private_performance_button():
    interaction = SimpleNamespace(user=SimpleNamespace(id=30), response=AsyncMock(), followup=AsyncMock())
    save("2026-12-17", player(skillTier="Skilled"))
    async def click():
        view = ProgressView(None)
        assert view.ratings.label == "My Performance"
        await view.ratings.callback(interaction)

    with patch("hll_ratings.member_rating", return_value=ratings.standings()["rows"][0]) as lookup:
        asyncio.run(click())
        lookup.assert_called_once_with(30)
        assert interaction.followup.send.await_args.kwargs["ephemeral"]
        fields = interaction.followup.send.await_args.kwargs["embed"].fields
        assert fields[0].value == "1,350"
        assert fields[1].name == "7DR rank" and fields[1].value == "1"
        assert fields[-1].value == "Hunter Rat"
