import asyncio
import json
import sqlite3
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import clan_t17_lookup
import member_progress
from cogs import my_progress as mp, HLLArmLeaderboard as arm, HLLInfLeaderboard as inf
from cogs.frontline_web import FrontlineWeb
from cogs.t17lookup import T17_ADMIN_ROLE_ID
from war_diary_stats import source_url


@pytest.fixture
def guild(tmp_path, monkeypatch):
    monkeypatch.setattr(mp, "STATE", tmp_path / "progress.json")
    monkeypatch.setattr(clan_t17_lookup, "CLAN_T17_MAP_FILE", str(tmp_path / "map.json"))
    monkeypatch.setenv("APPPIN", "test-user-pin")
    monkeypatch.setenv("FRONTLINE_ADMIN_PIN", "private-admin")
    guild = MagicMock(id=mp.MAIN_GUILD_ID, chunked=True, unavailable=False)
    member = NS(id=12, guild=guild, display_name="Fox", name="Fox", mention="<@12>", send=AsyncMock())
    guild.roles = member.roles = [NS(name=mp.ROLE_NAME, members=[member])]
    guild.get_member.return_value = member
    channel = NS(guild=guild, send=AsyncMock(return_value=NS(id=501)), get_partial_message=MagicMock())
    channel.get_partial_message.return_value.edit = AsyncMock()
    guild.get_channel_or_thread.return_value = channel
    bot = MagicMock()
    bot.get_guild.return_value = guild
    bot.get_channel.return_value = channel
    bot.get_cog.return_value = NS(refresh_override=AsyncMock(return_value=[]))
    return guild, member, bot, channel


def test_panel_pin_missing_member_and_reuse(guild):
    group, member, bot, channel = guild
    async def run():
        cog = mp.MyPerformance(bot)
        assert cog.view.is_persistent() and cog.review_view.is_persistent()
        await cog.publish()
        embed = channel.send.await_args.kwargs["embed"]
        assert embed.title == "My Performance" and embed.url.endswith("?view=my-performance")
        text = str(embed.to_dict())
        assert "Win ELO" in text and "armour" in text
        assert "test-user-pin" in text and "private-admin" not in text and "<@12>" in text
        assert not channel.send.await_args.kwargs["allowed_mentions"].users
        cog.lookup.set_manual_override(group.id, member.id, "a"*32, updated_by=4)
        await mp.MyPerformance(bot).publish()
        channel.send.assert_awaited_once()
        edit = channel.get_partial_message.return_value.edit
        assert "<@12>" not in str(edit.await_args.kwargs["embed"].to_dict())
        assert "a"*32 not in str(edit.await_args.kwargs["embed"].to_dict())
    asyncio.run(run())


@pytest.mark.parametrize("result", ["approve", "reject", "conflict", "self", "lostrole", "stale"])
def test_review_is_authorised_persistent_and_single_use(guild, result):
    group, member, bot, channel = guild
    async def run():
        cog = mp.MyPerformance(bot)
        interaction = NS(user=member, channel_id=mp.CHANNEL)
        pid = "b"*32
        assert "Sent" in await cog.submit(interaction, pid)
        assert "already" in await cog.submit(interaction, pid)
        assert not mp.current_id(cog.lookup.load_mapping(), member.id)
        before = cog.lookup.load_mapping()
        channel.send.assert_awaited_once()
        cog = mp.MyPerformance(bot)
        actor = MagicMock(spec=discord.Member, id=12 if result=="self" else 50, roles=[])
        click = NS(user=actor, guild_id=group.id, guild=group, channel_id=mp.SYNC_NOTIFICATION_CHANNEL_ID,
                   message=NS(id=501, edit=AsyncMock()), response=AsyncMock(), followup=AsyncMock())
        assert not await cog.review_view.interaction_check(click)
        actor.roles = [NS(id=T17_ADMIN_ROLE_ID)]
        assert await cog.review_view.interaction_check(click)
        if result == "lostrole":
            member.roles = []
        if result == "conflict":
            cog.lookup.set_manual_override(group.id, 9, pid, updated_by=6)
        if result == "stale":
            cog.lookup.set_manual_override(group.id, member.id, "c"*32, updated_by=6)
        await cog.review(click, result != "reject")
        if result in {"approve", "reject"}:
            await cog.review(click, True)
            assert not cog.pending
            assert "already closed" in click.followup.send.await_args.args[0]
            member.send.assert_awaited_once()
        else:
            assert cog.pending
        assert (mp.current_id(cog.lookup.load_mapping(), member.id) == pid) == (result == "approve")
        if result == "approve":
            with pytest.raises(RuntimeError, match="overrides changed"):
                cog.lookup._save_lookup_results(before)
            assert member_progress.hll_ratings.roster(member.id) == {pid: "Fox"}
        assert bot.get_cog.return_value.refresh_override.await_count == int(result == "approve")
    asyncio.run(run())


def test_submit_profile_url_and_invalid_input(guild):
    _, member, bot, _ = guild
    async def run():
        cog = mp.MyPerformance(bot)
        cog.submit = AsyncMock(return_value="Submitted")
        interaction = NS(user=member, channel_id=mp.CHANNEL, response=AsyncMock(), followup=AsyncMock())
        modal = mp.LinkModal(cog)
        modal.player._value = "https://hllrecords.com/profiles/" + "A1" * 16
        await modal.on_submit(interaction)
        cog.submit.assert_awaited_once_with(interaction, "a1" * 16)
        modal.player._value = "https://example.com/profiles/" + "a" * 32
        await modal.on_submit(interaction)
        interaction.response.send_message.assert_awaited_once()
        cog.submit.assert_awaited_once()
    asyncio.run(run())


def test_progress_scores_and_match_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(inf, "DB_FILE", tmp_path / "inf.db")
    monkeypatch.setattr(arm, "DB_FILE", tmp_path / "arm.db")
    with sqlite3.connect(inf.DB_FILE) as db:
        db.execute("CREATE TABLE submissions(user_id INT, stat TEXT, value INT, proof_verified INT)")
        db.executemany("INSERT INTO submissions VALUES (?, 'Most Kills', ?, ?)",
                       [(12,40,1), (12,60,1), (12,80,0), (112,90,1)])
    with sqlite3.connect(arm.DB_FILE) as db:
        db.execute("CREATE TABLE submissions_arm(crew_key TEXT, stat TEXT, value INT, proof_verified INT)")
        db.executemany("INSERT INTO submissions_arm VALUES (?, 'Most Infantry Kills', ?, ?)",
                       [("1,12,23",70,1),("112,23",95,1),("1,12",80,0)])
    monkeypatch.setattr(member_progress.hll_ratings, "roster", lambda uid: {"secret-id":"Fox"} if uid == 12 else {})
    monkeypatch.setattr(member_progress.hll_ratings, "history", lambda pid: [{"day":"2026-12-01","hscore":1500}])
    match = dict(stats_link="https://stats.example.com/games/10", match_date="03/12/26", map_name="Foy")
    imports = {source_url(match["stats_link"]): dict(updated_at="ok", rows=[
        dict(player_id="Other", kills=100), dict(player_id="SECRET-ID", kills=18, seconds=60)])}
    assert not member_progress.match_history([match, match], imports, "secret-id")
    web = object.__new__(FrontlineWeb)
    web.bot = MagicMock()
    web.bot.get_cog.return_value = NS(_get_match_records=lambda: [match], _stats_imports=imports)
    web._session_member = lambda req: (None, NS(id=12, name="test", display_name="Test", roles=[]))
    response = asyncio.run(web.my_progress(NS(query={"member_id": "112"})))
    assert "secret-id" not in response.text.lower()
    profile = json.loads(response.text)
    assert [s["value"] for s in profile["scores"]] == ["60","70"]
    assert profile["games"][0]["kills"] == 18 and profile["games"][0]["day"] == "2026-12-03"
    assert profile["ratings"][0]["hscore"] == 1500
    assert not member_progress.profile(112, True, [match], imports)["linked"]
    web._session_member = lambda req: (None, None)
    assert json.loads(asyncio.run(web.my_progress(None)).text) == {"member":None}
