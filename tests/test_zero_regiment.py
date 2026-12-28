import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from cogs import zero_regiment as z
from cogs.reaction_roles import ReactionRoleView, ZERO_ROLE_ID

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
        self.message = MagicMock(id=555, edit=AsyncMock())
        self.message.attachments = [MagicMock(filename=z.IMAGE_NAME)]
        self.channel.send.return_value = self.message
        self.channel.fetch_message = AsyncMock(return_value=self.message)
        self.channel.history.return_value.__aiter__.return_value = []
        self.channel.overwrites = {}
        self.guild = self.channel.guild
        self.guild.id = z.MAIN_GUILD_ID
        self.channel.set_permissions = AsyncMock()
        self.bot.get_channel.return_value = self.channel
        self.i = MagicMock()
        self.i.channel = self.channel
        self.i.guild = self.guild
        self.i.response = AsyncMock()
        self.i.followup.send = AsyncMock()
        self.i.user.get_role.return_value = None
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
        self.assertEqual(reopened.wanted(1), {1587151459731116133})

    async def test_priority_across_categories_and_selected_subset(self):
        self.records.preferences(1, "all")
        stages = [(7, 0, "Patrol Ribbon"), (7, 50, "Designated Marksman"),
                  (30, 50, "Campaign Star"), (30, 100, "Boozeless Brigadier"),
                  (90, 100, "Endurance Medal"), (90, 200, "Zero Percent Hero"),
                  (180, 200, "Iron Cross of Endurance")]
        for revision, (days, beers, expected) in enumerate(stages):
            self.records.record(1, revision, days, beers, TODAY)
            role, = self.records.wanted(1)
            self.assertEqual(z.AWARDS[role][2], expected)
        self.records.preferences(1, "selected", {1587151412553318410, 1587151301798666411})
        self.assertEqual(self.records.wanted(1), {1587151301798666411})

    async def test_existing_multiple_roles_are_consolidated_on_startup(self):
        self.records.record(1, 0, 180, 200, TODAY)
        self.records.preferences(1, "all")
        self.i.user.roles = [discord.Object(r) for r in [*z.AWARDS, ZERO_ROLE_ID]]
        self.bot.wait_until_ready = AsyncMock()
        await self.cog.wait_ready()
        await self.cog.weekly()
        removed = {call.args[0].id for call in self.i.user.remove_roles.await_args_list}
        self.assertEqual(removed, set(z.AWARDS) - {1587151459731116133})
        self.i.user.add_roles.assert_not_awaited()

    async def staff_preview(self, **kwargs):
        self.i.user.guild_permissions.administrator = False
        self.i.user.get_role.side_effect = lambda rid: discord.Object(rid) if rid == z.ADMIN_ROLE_ID else None
        self.i.edit_original_response = AsyncMock()
        member = MagicMock(id=2, bot=False, guild=self.guild)
        await z.ZeroRegiment.zerostats.callback(self.cog, self.i, member, **kwargs)
        reply = self.i.response.send_message.await_args
        self.assertTrue(reply.kwargs["ephemeral"])
        return reply.kwargs.get("view")

    async def test_staff_correction_and_reset_keep_history(self):
        self.records.record(2, 0, 7, 51, TODAY)
        self.cog.refresh = AsyncMock(return_value=True)
        view = await self.staff_preview(beers=12)
        self.assertEqual(self.records.profile(2)["beers"], 51)
        await view.confirm.callback(self.i)
        self.assertEqual(self.records.profile(2)["beers"], 12)
        self.assertEqual(self.records.profile(2)["days"], 7)
        view = await self.staff_preview(reset=True)
        await view.confirm.callback(self.i)
        row = self.records.profile(2)
        self.assertEqual((row["days"], row["beers"], row["mode"]), (0, 0, "off"))
        self.assertEqual(len(self.records.earned(2)), 2)
        self.assertEqual(self.cog.refresh.await_count, 2)
        self.guild.fetch_member.assert_not_awaited()
        self.channel.send.assert_not_awaited()

    async def test_staff_correction_upgrades_opted_in_member(self):
        self.records.preferences(2, "all")
        target = MagicMock(id=2, roles=[], add_roles=AsyncMock())
        self.guild.fetch_member.return_value = target
        view = await self.staff_preview(days=90, beers=200)
        await view.confirm.callback(self.i)
        target.add_roles.assert_awaited_once()
        self.assertEqual(target.add_roles.await_args.args[0].id, 1587151362586714213)
        self.assertEqual(len(self.records.earned(2)), 6)

    async def test_staff_command_rejects_unauthorised_conflicting_and_stale_changes(self):
        self.i.user.guild_permissions.administrator = False
        await z.ZeroRegiment.zerostats.callback(self.cog, self.i, MagicMock(bot=False), days=7)
        self.assertNotIn("view", self.i.response.send_message.await_args.kwargs)
        self.assertIsNone(await self.staff_preview(reset=True, days=7))
        self.assertIsNone(await self.staff_preview())
        view = await self.staff_preview(days=30)
        self.records.record(2, 0, 1, None, TODAY)
        await view.confirm.callback(self.i)
        self.assertEqual(self.records.profile(2)["days"], 1)
        view = await self.staff_preview(reset=True)
        self.i.user.get_role.side_effect = None
        await view.confirm.callback(self.i)
        self.assertEqual(self.records.profile(2)["days"], 1)

    async def test_beer_totals_carry_over_between_years(self):
        self.records.record(1, 0, 7, 49, date(2026, 12, 31))
        self.assertEqual(len(self.records.record(1, 1, None, 50, TODAY)), 1)
        with patch.object(z, "datetime") as clock:
            clock.now.return_value = datetime(2028, 1, 1)
            form = z.CheckIn(self.cog, 1)
            self.assertIn(form.beers, form.children)
            self.assertIn("50", form.beers.placeholder)
        self.assertEqual(len(self.records.record(1, 2, None, 100, date(2028, 1, 1))), 1)
        self.assertEqual(self.records.profile(1)["beers"], 100)

    async def test_only_cumulative_totals_and_fresh_forms(self):
        self.records.record(1, 0, 7, 50, TODAY)
        for rev, total in [(1, 49), (0, 51)]:
            with self.assertRaises(ValueError):
                self.records.record(1, rev, 0, total, TODAY)
        self.assertEqual(self.records.profile(1)["days"], 7)

    async def test_display_subset_and_hide(self):
        first, second = self.records.record(1, 0, 30, None, TODAY)
        self.records.preferences(1, "selected", {first})
        self.i.user.roles = [discord.Object(second)]
        await self.cog.sync_roles(self.i.user)
        self.assertEqual(self.i.user.remove_roles.await_args.args[0].id, second)
        self.assertEqual(self.i.user.add_roles.await_args.args[0].id, first)
        self.i.user.roles = [discord.Object(first)]
        await self.cog.sync_roles(self.i.user)
        self.assertEqual(self.i.user.add_roles.await_count, 1)
        self.records.preferences(1, "off")
        await self.cog.sync_roles(self.i.user)
        self.assertEqual(self.i.user.remove_roles.await_args.args[0].id, first)

    async def test_channel_access_is_enough_for_controls_and_board(self):
        self.channel.overwrites = {discord.Object(999): discord.PermissionOverwrite(view_channel=True)}
        self.assertTrue(await self.cog.board.interaction_check(self.i))
        await self.cog.board.stats.callback(self.i)
        self.i.response.send_modal.assert_awaited_once()
        self.records.record(1, 0, 180, 200, TODAY)
        await z.ZeroRegiment.thezeroboard.callback(self.cog, self.i)
        self.assertIn("Member", str(self.channel.send.await_args.kwargs["embed"].fields))
        self.i.user.get_role.assert_not_called()
        self.channel.overwrites_for.assert_not_called()
        self.channel.set_permissions.assert_not_awaited()

    async def test_controls_stay_in_designated_channel_and_server(self):
        self.channel.id = 123
        await z.ZeroRegiment.thezeroboard.callback(self.cog, self.i)
        self.channel.send.assert_not_awaited()
        self.channel.id = z.CHANNEL
        self.guild.id = 123
        self.assertFalse(await self.cog.board.interaction_check(self.i))

    async def test_former_viewers_are_omitted(self):
        self.records.record(1, 0, 180, 200, TODAY)
        self.channel.permissions_for.return_value.view_channel = False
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

    async def test_check_in_and_reset_edit_only_latest_board(self):
        self.channel.send.side_effect = [MagicMock(id=444), self.message]
        await self.cog.post(self.channel)
        await self.cog.post(self.channel)
        await self.cog.save(self.i, 0, 1, None)
        self.channel.fetch_message.assert_awaited_once_with(555)
        edit = self.message.edit.await_args.kwargs
        self.assertIn("Member · **1**", edit["embed"].fields[0].value)
        self.assertEqual(edit["embed"].image.url, f"attachment://{z.IMAGE_NAME}")
        self.assertEqual(len(edit["attachments"]), 1)
        artwork = edit["attachments"][0]
        self.assertIsInstance(artwork, discord.File)
        self.assertEqual(artwork.filename, z.IMAGE_NAME)
        self.assertNotIn("view", edit)
        await self.cog.save(self.i, 1, 0, None, reset=True)
        self.assertNotIn("Member", self.message.edit.await_args.kwargs["embed"].fields[0].value)
        self.assertEqual(self.channel.send.await_count, 2)

    async def test_refresh_restores_missing_image_each_time(self):
        self.cog.remember_board(self.message)
        self.message.attachments = []
        self.message.embeds = [discord.Embed(title=z.BOARD_TITLE)]
        uploads = []
        for _ in range(2):
            self.assertTrue(await self.cog.refresh(self.channel))
            edit = self.message.edit.await_args.kwargs
            artwork, = edit["attachments"]
            self.assertEqual(Path(artwork.fp.name), z.BOARD_IMAGE)
            self.assertEqual(edit["embed"].image.url, f"attachment://{artwork.filename}")
            uploads.append(artwork)
        self.assertIsNot(uploads[0], uploads[1])
        self.channel.send.assert_not_awaited()

    async def test_refresh_keeps_existing_image_when_upload_unavailable(self):
        self.cog.remember_board(self.message)
        self.channel.permissions_for.return_value.attach_files = False
        url = "https://cdn.discordapp.com/attachments/1/2/zero-regiment-awards.png"
        self.message.embeds = [discord.Embed(title=z.BOARD_TITLE).set_image(url=url)]
        with self.assertLogs(z.LOG, level="WARNING"):
            self.assertTrue(await self.cog.refresh(self.channel))
        edit = self.message.edit.await_args.kwargs
        self.assertEqual(edit["embed"].image.url, url)
        self.assertNotIn("attachments", edit)

    async def test_recovers_existing_board_and_saved_check_in(self):
        self.records.record(1, 0, 1, None, TODAY)
        self.message.author = self.bot.user
        self.message.embeds = [discord.Embed(title=z.BOARD_TITLE)]
        self.message.components = [MagicMock(children=[MagicMock(custom_id="zero:stats")])]
        review = MagicMock(author=self.bot.user, embeds=self.message.embeds, components=[])
        self.channel.history.return_value.__aiter__.return_value = [review, self.message]
        self.assertTrue(await self.cog.refresh(self.channel))
        self.assertIn("Member · **1**", self.message.edit.await_args.kwargs["embed"].fields[0].value)
        self.assertTrue(await self.cog.refresh(self.channel))
        self.channel.fetch_message.assert_awaited_once_with(555)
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
        self.channel.overwrites_for.assert_not_called()
        self.channel.set_permissions.assert_not_awaited()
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
        self.assertEqual(ReactionRoleView(None).children[-1].role_choices["zero"][1], ZERO_ROLE_ID)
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
