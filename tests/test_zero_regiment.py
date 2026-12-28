import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from cogs import zero_regiment as z
from cogs.reaction_roles import ReactionRoleView

TODAY = date(2027, 1, 4)


class ZeroTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "zero.db")
        self.bot = MagicMock()
        with patch.object(z, "data_path", return_value=self.path):
            self.cog = z.ZeroRegiment(self.bot)
        self.addCleanup(self.cog.cog_unload)
        self.records = self.cog.records
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id = z.CHANNEL
        self.channel.send = AsyncMock()
        self.channel.overwrites = {}
        self.guild = self.channel.guild
        self.guild.id = z.MAIN_GUILD_ID
        self.channel.overwrites_for.side_effect = lambda target: discord.PermissionOverwrite(
            view_channel=target is not self.guild.default_role, send_messages=True, read_message_history=True)
        self.channel.set_permissions = AsyncMock()
        self.bot.get_channel.return_value = self.channel
        self.i = MagicMock()
        self.i.channel = self.channel
        self.i.guild = self.guild
        self.i.response = AsyncMock()
        self.i.followup.send = AsyncMock()
        self.i.user.id = 1
        self.i.user.guild = self.guild
        self.i.user.display_name = "Member"
        self.guild.get_member.return_value = self.i.user
        self.guild.fetch_member = AsyncMock(return_value=self.i.user)
        self.i.user.add_roles = AsyncMock()
        self.i.user.remove_roles = AsyncMock()

    async def test_milestones_reset_and_restart(self):
        records = self.records
        self.assertEqual(records.profile(1)["mode"], "off")
        self.assertEqual(len(records.record(1, 0, 180, 49, TODAY)), 4)
        self.assertFalse(records.wanted(1))
        self.assertEqual(len(records.record(1, 1, None, 200, TODAY)), 3)
        self.assertEqual(records.record(1, 2, 0, None, TODAY), [])
        self.assertEqual(records.profile(1)["beers"], 200)
        self.assertEqual(records.record(1, 3, 180, None, TODAY), [])
        records.preferences(1, "all")
        records.preferences(1, "off")
        reopened = z.Records(self.path)
        self.addCleanup(reopened.db.close)
        self.assertFalse(reopened.wanted(1))
        self.assertEqual(len(reopened.earned(1)), 7)
        reopened.preferences(1, "all")
        self.assertEqual(reopened.wanted(1), set(z.AWARDS))

    async def test_only_cumulative_2027_totals_and_fresh_forms(self):
        self.records.record(1, 0, 7, 50, TODAY)
        for when, rev, total in [(date(2026, 12, 31), 1, 60), (date(2028, 1, 1), 1, 60),
                                 (TODAY, 1, 49), (TODAY, 0, 51)]:
            with self.assertRaises(ValueError):
                self.records.record(1, rev, 0, total, when)
        self.assertEqual(self.records.profile(1)["days"], 7)

    async def test_display_subset_and_hide(self):
        first, second = self.records.record(1, 0, 30, None, TODAY)
        self.records.preferences(1, "selected", {first})
        self.i.user.roles = [discord.Object(second), discord.Object(z.ZERO_ROLE_ID)]
        await self.cog.sync_roles(self.i.user)
        self.assertEqual(self.i.user.remove_roles.await_args.args[0].id, second)
        self.assertEqual(self.i.user.add_roles.await_args.args[0].id, first)
        self.i.user.roles = [discord.Object(first)]
        await self.cog.sync_roles(self.i.user)
        self.assertEqual(self.i.user.add_roles.await_count, 1)
        self.records.preferences(1, "off")
        await self.cog.sync_roles(self.i.user)
        self.assertEqual(self.i.user.remove_roles.await_args.args[0].id, first)

    async def test_admin_role_can_view_without_exempting_other_roles(self):
        admin = MagicMock(spec=discord.Role, id=1213495462632361994)
        other = MagicMock(spec=discord.Role, id=1234)
        admin.permissions = other.permissions = discord.Permissions.none()
        self.channel.overwrites = {admin: discord.PermissionOverwrite(view_channel=True)}
        self.assertTrue(z.private(self.channel))
        self.i.user.get_role.return_value = None
        self.assertFalse(await z.allowed(self.i))
        self.channel.overwrites[other] = discord.PermissionOverwrite(view_channel=True)
        self.assertFalse(z.private(self.channel))
        self.assertEqual(set(z.extra_grants(self.channel)), {other})

    async def test_bot_role_overwrite_allows_only_this_bot(self):
        self.guild.me = MagicMock(spec=discord.Member, id=100)
        role = MagicMock(spec=discord.Role, id=101)
        role.permissions = discord.Permissions.none()
        self.channel.overwrites = {role: discord.PermissionOverwrite(view_channel=True)}
        self.guild.self_role = role
        self.assertTrue(z.private(self.channel))
        self.guild.self_role = None
        self.assertFalse(z.private(self.channel))
        self.guild.self_role = MagicMock(spec=discord.Role, id=102)
        self.assertFalse(z.private(self.channel))

    async def test_admin_review_and_repair(self):
        role = MagicMock(spec=discord.Role, id=1234, mention="<@&1234>")
        role.permissions = discord.Permissions.none()
        grant = discord.PermissionOverwrite(view_channel=True, send_messages=False)
        self.channel.overwrites = {role: grant}
        with self.assertLogs(z.LOG, level="WARNING") as logs:
            await self.cog.weekly()
            await self.cog.weekly()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("1234", logs.output[0])
        self.i.user.guild_permissions.administrator = True
        await z.ZeroRegiment.thezeroboard.callback(self.cog, self.i)
        prompt = self.i.response.send_message.await_args
        self.assertTrue(prompt.kwargs["ephemeral"])
        self.assertIn(role.mention, prompt.args[0])
        self.channel.set_permissions.assert_not_awaited()
        self.guild.fetch_channel = AsyncMock(return_value=self.channel)
        self.i.edit_original_response = AsyncMock()
        await prompt.kwargs["view"].children[0].callback(self.i)
        changes = self.channel.set_permissions.await_args.kwargs["overwrite"]
        self.assertIsNone(changes.view_channel)
        self.assertFalse(changes.send_messages)
        self.channel.send.assert_not_awaited()
        self.assertTrue(z.private(self.channel))

    async def test_repair_rechecks_authority_and_targets(self):
        view = z.RepairAccess([discord.Object(999)])
        self.i.user.guild_permissions.administrator = False
        await view.children[0].callback(self.i)
        self.i.response.send_message.assert_awaited_once()
        self.i.user.guild_permissions.administrator = True
        self.guild.fetch_channel = AsyncMock(return_value=self.channel)
        self.i.edit_original_response = AsyncMock()
        await view.children[0].callback(self.i)
        self.channel.set_permissions.assert_not_awaited()

    async def test_privacy_and_board(self):
        self.assertTrue(await z.allowed(self.i))
        self.channel.id = 123
        await z.ZeroRegiment.thezeroboard.callback(self.cog, self.i)
        self.channel.send.assert_not_awaited()
        self.channel.id = z.CHANNEL
        self.channel.overwrites = {discord.Object(999): discord.PermissionOverwrite(view_channel=True)}
        self.assertFalse(await z.allowed(self.i))
        self.channel.overwrites = {}
        self.i.user.get_role.return_value = None
        self.assertFalse(await z.allowed(self.i))
        self.records.record(1, 0, 180, 200, TODAY)
        await self.cog.post(self.channel)
        self.assertNotIn("Member", str(self.channel.send.await_args.kwargs["embed"].fields))

    async def test_private_confirmation_and_no_duplicate_notification(self):
        await self.cog.save(self.i, 0, 7, None)
        result = self.i.followup.send.await_args
        self.assertTrue(result.kwargs["ephemeral"])
        self.assertIn("Patrol Ribbon", result.args[0])
        self.assertIsInstance(result.kwargs["view"], z.AwardControls)
        self.i.user.add_roles.assert_not_awaited()
        await self.cog.save(self.i, 1, 0, None, reset=True)
        await self.cog.save(self.i, 2, 7, None)
        self.assertNotIn("Unlocked", self.i.followup.send.await_args.args[0])
        self.channel.send.assert_not_awaited()

    async def test_monday_and_on_demand(self):
        with patch.object(z, "datetime") as clock:
            clock.now.return_value = datetime(2027, 1, 4, 8, 59)
            await self.cog.weekly()
            self.channel.send.assert_not_awaited()
            clock.now.return_value = datetime(2027, 1, 4, 9, 0)
            await self.cog.weekly()
            await self.cog.weekly()
            self.channel.send.assert_awaited_once()
        await z.ZeroRegiment.thezeroboard.callback(self.cog, self.i)
        self.assertEqual(self.channel.send.await_count, 2)
        for post in self.channel.send.await_args_list:
            artwork = post.kwargs["file"]
            self.assertEqual(Path(artwork.fp.name).name, "Zero Regiment Desert Service Awards.png")
            self.assertEqual(post.kwargs["embed"].image.url, f"attachment://{artwork.filename}")

    async def test_board_without_attach_permission(self):
        self.channel.permissions_for.return_value.attach_files = False
        with self.assertLogs(z.LOG, level="WARNING"):
            await self.cog.post(self.channel)
        post = self.channel.send.await_args.kwargs
        self.assertNotIn("file", post)
        self.assertIsNone(post["embed"].image.url)

    async def test_views(self):
        self.assertTrue(self.cog.board.is_persistent())
        self.assertEqual(len(self.cog.board.children), 5)
        self.assertEqual(ReactionRoleView(None).children[-1].role_choices["zero"][1], z.ZERO_ROLE_ID)
        if hasattr(discord.ui, "FileUpload"):
            review = z.Review()
            self.assertFalse(review.photo.required)
            self.assertEqual(review.to_components()[-1]["component"]["type"], 19)
            await review.on_submit(self.i)
            self.channel.send.assert_awaited_once()
            photo = MagicMock(content_type="image/png", width=200, size=500)
            photo.to_file = AsyncMock()
            self.guild.filesize_limit = 1000
            review.photo.values.append(photo)
            await review.on_submit(self.i)
            post = self.channel.send.await_args.kwargs
            self.assertEqual(post["files"], [photo.to_file.return_value])
            self.assertEqual(post["embed"].image.url, "attachment://review.png")

    async def test_channel_setup_preserves_unrelated_permissions(self):
        everyone = discord.PermissionOverwrite(add_reactions=False)
        access = discord.PermissionOverwrite(attach_files=True)
        self.channel.overwrites_for.side_effect = lambda target: (
            everyone if target is self.guild.default_role else access)
        self.guild.fetch_channel = AsyncMock(return_value=self.channel)
        await self.cog.weekly()
        self.assertFalse(everyone.view_channel)
        self.assertFalse(everyone.add_reactions)
        self.assertTrue(access.view_channel and access.send_messages and access.read_message_history)
        self.assertTrue(access.attach_files)
        self.assertEqual(self.channel.set_permissions.await_count, 2)

