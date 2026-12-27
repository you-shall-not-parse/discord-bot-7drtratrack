import asyncio
import io
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from PIL import Image, ImageChops

from cogs.wardiary import DIARYBOARD_CHANNEL_ID, WarDiaryCog, _due_diary_month
from config.common import MAIN_GUILD_ID, PROJECT_ROOT
from diary_board import PANELS, SPECIALIST_PANELS, caption, month_options, parse_month, rankings, render_poster, render_specialist_poster
from war_diary_stats import leaderboard, source_url


def player(name, kills, seconds=600, **stats):
    return dict(player_id=name, name=f"[7DR] {name}", kills=kills, deaths=2,
                seconds=seconds, **stats)


def december():
    records, imports = [], {}
    for index, (day, players) in enumerate([
        ("30/11/26", [player("Rain", 999)]),
        ("01/12/26", [player("Rain", 11, 60, combat=100, support=0), player("Blue", 70)]),
        ("2026-12-07", [player("Rain", 2, 120, combat=200), player("Blue", 50)]),
        ("31/12/2026", [player("Rain", 5, 420, combat=300, support=100)]),
        ("01/01/27", [player("Blue", 999)]),
        ("08/12/27", [player("Blue", 999)]),
        ("31/11/26", [player("Blue", 999)]),
    ], 1):
        link = f"https://stats.example.com/games/{index}"
        records.append(dict(match_date=day, stats_link=link))
        players.append(dict(player("Opponent", 500), name="Opponent"))
        imports[source_url(link)] = dict(updated_at="2027-01-05", rows=players)
    return leaderboard(records, imports, year=2026, month=12)


def test_calendar_month_categories_and_kpm_qualification():
    board = december()
    assert board["imported"] == board["recorded"] == 3
    leaders = rankings(board["rows"])
    assert leaders == {
        "kills": [("[7DR] Blue", "120"), ("[7DR] Rain", "18")],
        "deaths": [("[7DR] Rain", "6"), ("[7DR] Blue", "4")],
        "combat": [("[7DR] Rain", "600")],
        "support": [("[7DR] Rain", "100*")],
        "matches": [("[7DR] Rain", "3"), ("[7DR] Blue", "2")],
        "kills_per_minute": [("[7DR] Rain", "1.80")],
        "best_kills": [("[7DR] Blue", "70"), ("[7DR] Rain", "11")],
    }
    assert "partial" in caption(date(2026, 12, 1), board)


def test_top_five_per_category_and_full_precision_kpm():
    rows = [dict(player(name, 100, seconds=seconds, combat=1, support=0),
                 matches=3, best_kills=40, score_matches={"combat": 3, "support": 3})
            for name, seconds in zip("ABCDEFG", (0, 6002, 6001, 7000, 8000, 9000, 10000))]
    leaders = rankings(rows)
    assert all(len(panel) == 5 for panel in leaders.values())
    assert leaders["kills_per_minute"][:2] == [("[7DR] C", "1.00"), ("[7DR] B", "1.00")]
    assert leaders["matches"][0] == ("[7DR] A", "3")


def test_vehicle_roles_use_linked_ids_and_prefer_manual_overrides():
    roles = {
        1099031811692183564: SimpleNamespace(members=[SimpleNamespace(id=1)]),
        1259814883248177196: SimpleNamespace(members=[SimpleNamespace(id=2), SimpleNamespace(id=3)]),
    }
    guild = SimpleNamespace(unavailable=False, chunked=True, get_role=roles.get)
    cog = object.__new__(WarDiaryCog)
    cog.bot = SimpleNamespace(get_guild=lambda _: guild)
    mapping = {
        "manual_overrides": {f"{MAIN_GUILD_ID}:1": {"t17_id": "ARMOUR"}},
        "resolved_members": {
            f"{MAIN_GUILD_ID}:Basic Trained:1": {"t17_id": "old"},
            f"{MAIN_GUILD_ID}:Basic Trained:2": {"t17_id": "infantry"},
        },
    }
    with patch("clan_t17_lookup.ClanT17Lookup.load_mapping", return_value=mapping):
        assert asyncio.run(cog._vehicle_players()) == {
            "vehicles_22nd": {"armour"}, "vehicles_1_5th": {"infantry"}
        }


def test_specialist_awards_positive_top_five_and_template():
    rows = [dict(name=name, player_id=name, matches=3,
                 score_matches={k: 2 if name == "A" else 3 for k in ("vehicles_destroyed", "grenade_kills", "satchel_kills")},
                 **{k: value for k in ("vehicles_destroyed", "grenade_kills", "satchel_kills")})
            for name, value in zip("BACDEFGH", [8, 8, 6, 5, 4, 3, 0, None])]
    units = {"vehicles_22nd": {"a", "c"}, "vehicles_1_5th": {"b", "d", "c"}}
    leaders = rankings(rows, specialist=True, unit_players=units)
    assert leaders.pop("vehicles_22nd") == [("A", "8*"), ("C", "6")]
    assert leaders.pop("vehicles_1_5th") == [("B", "8"), ("C", "6"), ("D", "5")]
    assert all(v == [("A", "8*"), ("B", "8"), ("C", "6"), ("D", "5"), ("E", "4")] for v in leaders.values())
    assert not any(rankings(rows[-2:], specialist=True).values())
    png = render_specialist_poster(date(2026, 12, 1), {"rows": rows}, units)
    with Image.open(io.BytesIO(png)) as rendered, Image.open(
        PROJECT_ROOT / "data" / "Page 3 Specialist awards leaderboard poster.png"
    ) as original:
        diff = ImageChops.difference(original.convert("RGB"), rendered)
        assert diff.crop((430, 160, 650, 198)).getbbox()
        assert not diff.crop((0, 240, 1024, 520)).getbbox()
        for start, end, centre, lines in SPECIALIST_PANELS.values():
            for y in lines:
                assert diff.crop((start, y-10, end, y+10)).getbbox()
                assert diff.crop((centre-50, y-10, centre+50, y+10)).getbbox()


def test_names_with_descenders_keep_same_rank_size_and_baseline():
    rows = [dict(name=name, player_id=name, matches=1, satchel_kills=score,
                 score_matches={"satchel_kills": 1})
            for name, score in [("SSG Juan Kerr", 2), ("SSG Betty Boom", 1)]]
    png = render_specialist_poster(date(2026, 12, 1), {"rows": rows}, {})
    with Image.open(io.BytesIO(png)) as rendered, Image.open(
        PROJECT_ROOT / "data" / "Page 3 Specialist awards leaderboard poster.png"
    ) as original:
        diff = ImageChops.difference(original.convert("RGB"), rendered)
        x, _, _, lines = SPECIALIST_PANELS["satchel_kills"]
        prefixes = [diff.crop((x, y-10, x+23, y+10)).getbbox() for y in lines[:2]]
        assert prefixes[0] and prefixes[0] == prefixes[1]


def test_month_picker_uses_recorded_months_only():
    records = [dict(match_date=d) for d in ["01/01/27", "31/12/26", "24/12/26", "01/12/25", "bad"]]
    today = date(2027, 1, 5)
    assert month_options(records, "", today) == ["Jan 2027", "Dec 2026", "Dec 2025"]
    assert month_options(records, "dec 26", today) == ["Dec 2026"]
    assert month_options(records, "", date(2026, 12, 30)) == ["Dec 2026", "Dec 2025"]
    assert parse_month("Dec 2026") == parse_month("december 26") == date(2026, 12, 1)
    with pytest.raises(ValueError):
        parse_month("Dec")


def test_poster_uses_supplied_art_and_fills_every_printed_panel():
    poster = render_poster(date(2026, 12, 1), december())
    with Image.open(io.BytesIO(poster)) as rendered, Image.open(
        PROJECT_ROOT / "data" / "Vintage Rat Radio Poster1.png"
    ) as original:
        assert rendered.size == original.size == (1122, 1402)
        diff = ImageChops.difference(original.convert("RGB"), rendered)
        assert diff.crop((400, 180, 625, 218)).getbbox()
        assert not diff.crop((0, 280, 1024, 365)).getbbox()
        assert diff.crop((160, 1356, 1122, 1402)).getbbox()
        for start, end, value, centres in PANELS.values():
            y = centres[0]
            assert diff.crop((start, y - 10, end, y + 10)).getbbox()
            assert diff.crop((value - 50, y - 10, value + 50, y + 10)).getbbox()


@pytest.mark.parametrize("utc, expected", [
    ("2026-12-23T10:00", None),
    ("2027-01-01T08:59", None),
    ("2027-01-01T09:00", date(2026, 12, 1)),
    ("2027-02-01T09:00", date(2027, 1, 1)),
    ("2027-07-01T07:59", None),
    ("2027-07-01T08:00", date(2027, 6, 1)),
    ("2027-07-02T02:00", date(2027, 6, 1)),
    ("2028-03-01T09:00", date(2028, 2, 1)),
])
def test_uk_schedule(utc, expected):
    assert _due_diary_month(datetime.fromisoformat(utc).replace(tzinfo=timezone.utc)) == expected


@pytest.fixture(autouse=True)
def isolate_ratings(tmp_path, monkeypatch):
    monkeypatch.setattr("hll_ratings.DB_PATH", tmp_path / "ratings.db")


def publisher():
    cog = object.__new__(WarDiaryCog)
    cog._diaryboard_lock = asyncio.Lock()
    cog._state = {}
    cog._save_state = MagicMock(return_value=True)
    cog.get_kills_leaderboard = MagicMock(return_value=december())
    channel = MagicMock(spec=discord.TextChannel)
    channel.guild = SimpleNamespace(id=MAIN_GUILD_ID)
    channel.permissions_for.return_value = discord.Permissions.all()
    post = SimpleNamespace(id=987, jump_url="https://discord.com/channels/1/2/987", edit=AsyncMock())
    channel.send = AsyncMock(return_value=post)
    channel.fetch_message = AsyncMock(return_value=post)
    cog.bot = SimpleNamespace(get_guild=lambda _: None, get_channel=MagicMock(return_value=channel))
    return cog, channel, post


def test_command_posts_here_and_scheduler_sends_fresh_results_once_in_target_channel():
    async def run():
        cog, channel, post = publisher()
        interaction = SimpleNamespace(response=AsyncMock(), followup=AsyncMock())
        with patch("cogs.wardiary.render_poster", return_value=b"image"), patch("cogs.wardiary._utcnow") as now:
            now.return_value = datetime(2026, 12, 23, tzinfo=timezone.utc)
            await WarDiaryCog.diaryboard.callback(cog, interaction, "Dec 2026")
            interaction.response.defer.assert_awaited_once_with(thinking=True)
            preview = interaction.followup.send.await_args.kwargs
            assert "Month in progress" in preview["content"]
            assert [f.filename for f in preview["files"]] == ["7dr-diaryboard-2026-12.png", "7dr-diaryboard-2026-12-page-2.png", "7dr-diaryboard-2026-12-page-3.png"]
            assert "No HLL Records ratings" in preview["content"]
            assert not preview.get("ephemeral")
            cog.bot.get_channel.assert_not_called()
            assert cog._state == {}
            cog._save_state.assert_not_called()
            now.return_value = datetime(2027, 1, 1, 8, 59, tzinfo=timezone.utc)
            await cog.post_monthly_diaryboard()
            channel.send.assert_not_awaited()
            cog.get_kills_leaderboard.return_value = {**december(), "imported": 4, "recorded": 4}
            now.return_value = datetime(2027, 1, 1, 9, tzinfo=timezone.utc)
            await cog.post_monthly_diaryboard()
            cog.bot.get_channel.assert_called_once_with(1097984095411253279)
            final = channel.send.await_args.kwargs
            assert "Month in progress" not in final["content"]
            assert "4 of 4" in final["content"]
            assert [f.filename for f in final["files"]] == [f.filename for f in preview["files"]]
            assert cog._state["diary_boards"]["2026-12"] == {
                "message_id": 987, "channel_id": DIARYBOARD_CHANNEL_ID, "final": True
            }
            cog._save_state.assert_called_once()
            restarted, _, _ = publisher()
            restarted._state = cog._state.copy()
            await restarted.post_monthly_diaryboard()
            restarted.bot.get_channel.assert_not_called()
            await WarDiaryCog.diaryboard.callback(cog, interaction, "Dec 2026")
            assert interaction.followup.send.await_count == 2
            post.edit.assert_not_awaited()
            channel.send.assert_awaited_once()
            cog._save_state.assert_called_once()
    asyncio.run(run())


def test_manual_page_one_only_skips_ratings_and_leaves_schedule_untouched():
    cog, channel, _ = publisher()
    interaction = SimpleNamespace(response=AsyncMock(), followup=AsyncMock())
    option = WarDiaryCog.diaryboard.get_parameter("page2")
    assert option.type == discord.AppCommandOptionType.boolean and not option.required
    with patch("cogs.wardiary.render_poster", return_value=b"image"), patch(
        "cogs.wardiary._utcnow", return_value=datetime(2026, 12, 23, tzinfo=timezone.utc)
    ), patch("hll_ratings.standings") as standings, patch("cogs.wardiary.render_ratings_poster") as render:
        asyncio.run(WarDiaryCog.diaryboard.callback(cog, interaction, "Dec 2026", page2=False, page3=False))
    standings.assert_not_called()
    render.assert_not_called()
    preview = interaction.followup.send.await_args.kwargs
    assert [f.filename for f in preview["files"]] == ["7dr-diaryboard-2026-12.png"]
    assert "Month in progress" in preview["content"]
    assert "Page 2" not in preview["content"] and "HLL Records" not in preview["content"]
    channel.send.assert_not_awaited()
    assert cog._state == {}


def test_ratings_failure_still_sends_war_diary_page():
    async def run():
        cog, channel, _ = publisher()
        with patch("cogs.wardiary.render_poster", return_value=b"image"), patch(
            "hll_ratings.standings", side_effect=OSError("offline")
        ):
            await cog._publish_diaryboard(date(2026, 12, 1))
        files = channel.send.await_args.kwargs["files"]
        assert len(files) == 2 and files[-1].filename.endswith("-page-3.png")
        assert "temporarily unavailable" in channel.send.await_args.kwargs["content"]
    asyncio.run(run())


def test_old_manual_test_cannot_suppress_scheduled_post_in_new_channel():
    async def run():
        cog, channel, _ = publisher()
        cog._state["diary_boards"] = {"2026-12": {"message_id": 123, "final": True}}
        with patch("cogs.wardiary.render_poster", return_value=b"image"), patch(
            "cogs.wardiary._utcnow", return_value=datetime(2027, 1, 1, 9, tzinfo=timezone.utc)
        ):
            await cog.post_monthly_diaryboard()
            channel.fetch_message.assert_not_awaited()
            channel.send.assert_awaited_once()
    asyncio.run(run())


def test_no_empty_post_and_retry_failed_scheduled_send():
    async def run():
        cog, channel, post = publisher()
        with patch("cogs.wardiary.render_poster", return_value=b"image"), patch(
            "cogs.wardiary._utcnow", return_value=datetime(2027, 1, 1, 9, tzinfo=timezone.utc)
        ):
            cog.get_kills_leaderboard.side_effect = [{"rows": []}, december(), december()]
            await cog.post_monthly_diaryboard()
            channel.send.assert_not_awaited()
            channel.send.side_effect = [OSError("offline"), post]
            await cog.post_monthly_diaryboard()
            cog._save_state.assert_not_called()
            await cog.post_monthly_diaryboard()
            assert channel.send.await_count == 2
            cog.get_kills_leaderboard.assert_called_with(year=2026, month=12)
            cog._save_state.assert_called_once()
    asyncio.run(run())
