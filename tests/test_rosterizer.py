import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

from cogs import rosterizer as r


def forbidden():
    return discord.Forbidden(NS(status=403, reason="Forbidden"), {"code": 50001, "message": "Missing Access"})


@pytest.fixture
def setup():
    with patch.object(r.Rosterizer, "_load_state", return_value={}):
        cog = r.Rosterizer(MagicMock())
    cog._save_state = MagicMock()
    cog.lookup.resolved_members_for_role = MagicMock(return_value=[])
    role = MagicMock(id=r.HELL_EU_S5["role_id"], mention="<@&123>")
    channel = MagicMock(spec=discord.TextChannel)
    channel.send = AsyncMock(return_value=NS(id=123))
    channel.fetch_message = AsyncMock()
    admin = MagicMock(spec=discord.Member, id=789, roles=[NS(id=r.ROSTER_LOCK_ADMIN_ROLE_IDS[0])])
    guild = MagicMock(id=r.GUILD_ID, chunked=True)
    guild.name = "7DR"
    guild.get_member.return_value = admin
    guild.get_channel.return_value = channel
    guild.get_role.return_value = role
    cog.bot.get_guild.return_value = guild
    role.members = [NS(id=i, guild=guild, name=f"user{i}", display_name=f"Member{i}", roles=[role],
                       remove_roles=AsyncMock()) for i in [1, 2]]
    interaction = NS(user=admin, guild=guild, guild_id=guild.id, response=AsyncMock(),
                     edit_original_response=AsyncMock())
    return cog, role, channel, interaction


@pytest.mark.parametrize("action", ["confirm", "cancel", "timeout", "changed", "revoked"])
def test_clear_prompt(setup, action):
    cog, role, channel, interaction = setup
    cog._set_roster_locked(r.GUILD_ID, True)
    members = list(role.members)

    async def choose(view):
        assert await view.interaction_check(interaction)
        stranger = NS(user=NS(id=9), guild_id=r.GUILD_ID, response=AsyncMock())
        assert not await view.interaction_check(stranger)
        if action == "timeout":
            return True
        if action == "changed":
            role.members.pop()
        if action == "revoked":
            interaction.user.roles = []
        await (view.cancel if action == "cancel" else view.confirm).callback(interaction)
        return False

    async def run():
        with patch.object(r.ClearRosterView, "wait", choose):
            await r.Rosterizer.clearroster.callback(cog, interaction)
        assert interaction.response.defer.await_args_list[0].kwargs["ephemeral"]
        assert "**2**" in interaction.edit_original_response.await_args_list[0].kwargs["content"]
        assert cog._is_roster_locked(r.GUILD_ID)
        if action != "confirm":
            for member in members:
                member.remove_roles.assert_not_awaited()
            channel.send.assert_not_awaited()
            return
        assert "Removed 2 of 2" in interaction.edit_original_response.await_args.kwargs["content"]
        assert "HellEU S5 (0)" in channel.send.await_args.kwargs["embed"].description
        for member in members:
            member.remove_roles.assert_awaited_once()
            assert member.remove_roles.await_args.args == (role,)
            after = NS(id=member.id, roles=[], guild=interaction.guild, add_roles=AsyncMock())
            await cog.on_member_update(member, after)
            after.add_roles.assert_not_awaited()
        assert not cog._pending_clears

    asyncio.run(run())


def test_failed_member_remains_and_old_pages_are_removed(setup):
    cog, role, channel, interaction = setup
    role.members[1].remove_roles.side_effect = forbidden()
    first = NS(id=10, edit=AsyncMock())
    extra = NS(id=11, delete=AsyncMock())
    channel.fetch_message.side_effect = [first, extra]
    cog._set_roster_message_ids(r.GUILD_ID, "hell_eu_s5", [10, 11])
    result = asyncio.run(cog._clear_roster(interaction.guild, {1, 2}, interaction.user.id))
    assert "Failed 1" in result and "<@2>" in result
    assert "Member2" in first.edit.await_args.kwargs["embed"].description
    assert "Member1" not in first.edit.await_args.kwargs["embed"].description
    extra.delete.assert_awaited_once()
    assert cog._get_roster_message_ids(r.GUILD_ID, "hell_eu_s5") == [10]


@pytest.mark.parametrize("operation", ["fetch", "send"])
def test_channel_denied_is_reported_without_duplicate_messages(setup, operation, caplog):
    cog, role, channel, interaction = setup
    role.members = []
    ids = [99] if operation == "fetch" else []
    cog._set_roster_message_ids(r.GUILD_ID, "hell_eu_s5", ids)
    channel.fetch_message.side_effect = channel.send.side_effect = forbidden()
    asyncio.run(cog.on_ready())
    result = asyncio.run(cog._clear_roster(interaction.guild, set(), interaction.user.id))
    assert "could not be updated" in result and str(r.OUTPUT_CHANNEL_ID) in result
    assert "50001" in caplog.text
    assert cog._get_roster_message_ids(r.GUILD_ID, "hell_eu_s5") == ids
    if ids:
        channel.send.assert_not_awaited()
