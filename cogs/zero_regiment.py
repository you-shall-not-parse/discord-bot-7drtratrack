"""Private, voluntary check-ins for The Zero Regiment."""
from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import MAIN_GUILD_ID
from data_paths import data_path

CHANNEL = 1587148390238789766
ADMIN_ROLE_ID = 1213495462632361994
BOARD_TITLE = "🟢 The Zero Regiment • Weekly leaderboard"
IMAGE_NAME = "zero-regiment-awards.png"
BOARD_IMAGE = Path(__file__).resolve().parents[1] / "data" / "Zero Regiment Desert Service Awards.png"
LONDON = ZoneInfo("Europe/London")
LOG = logging.getLogger(__name__)
# Lowest to highest display priority across both categories.
AWARDS = {
    1587151376004284617: ("days", 7, "Patrol Ribbon"),
    1587151216176275607: ("beers", 50, "Designated Marksman"),
    1587151412553318410: ("days", 30, "Campaign Star"),
    1587151301798666411: ("beers", 100, "Boozeless Brigadier"),
    1587151435559211059: ("days", 90, "Endurance Medal"),
    1587151362586714213: ("beers", 200, "Zero Percent Hero"),
    1587151459731116133: ("days", 180, "Iron Cross of Endurance"),
}
MODES = {"all": "Highest unlocked award", "selected": "Highest selected award", "off": "Hidden"}


class Records:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        if os.name == "posix" and path != ":memory:":
            os.chmod(path, 0o600)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS members(
                uid INTEGER PRIMARY KEY, days INTEGER DEFAULT 0, beers INTEGER DEFAULT 0,
                mode TEXT DEFAULT 'off', revision INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS awards(
                uid INTEGER, role INTEGER, earned TEXT, selected INTEGER DEFAULT 0,
                PRIMARY KEY(uid, role));
            CREATE TABLE IF NOT EXISTS boards(monday TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS latest_board(channel INTEGER PRIMARY KEY, message INTEGER);
            CREATE TABLE IF NOT EXISTS pending(uid INTEGER PRIMARY KEY);
        """)

    def profile(self, uid):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO members(uid) VALUES (?)", (uid,))
        return self.db.execute("SELECT * FROM members WHERE uid=?", (uid,)).fetchone()

    def earned(self, uid):
        return dict(self.db.execute("SELECT role, selected FROM awards WHERE uid=?", (uid,)))

    def record(self, uid, revision, days, beers, today, *, correction=False):
        old = self.profile(uid)
        if revision != old["revision"]:
            raise ValueError("Your figures have changed. Please reopen the form.")
        if days is None and beers is None:
            raise ValueError("Enter at least one total.")
        minimum = 0 if correction else old["beers"]
        if beers is not None and not minimum <= beers <= 99999:
            raise ValueError(f"Enter a running beer total between {minimum} and 99999.")
        if days is not None and not 0 <= days <= 99999:
            raise ValueError("Enter a whole number of days from 0 to 99999.")
        totals = dict(days=old["days"] if days is None else days,
                      beers=old["beers"] if beers is None else beers)
        new = []
        with self.db:
            self.db.execute("UPDATE members SET days=?, beers=?, revision=revision+1 WHERE uid=?",
                            (totals["days"], totals["beers"], uid))
            for role, (metric, target, _) in AWARDS.items():
                if totals[metric] >= target and self.db.execute(
                    "INSERT OR IGNORE INTO awards(uid, role, earned) VALUES (?,?,?)",
                    (uid, role, today.isoformat()),
                ).rowcount:
                    new.append(role)
        return new

    def preferences(self, uid, mode, selected=None):
        self.profile(uid)
        with self.db:
            self.db.execute("UPDATE members SET mode=? WHERE uid=?", (mode, uid))
            if selected is not None:
                self.db.execute("UPDATE awards SET selected=0 WHERE uid=?", (uid,))
                self.db.executemany("UPDATE awards SET selected=1 WHERE uid=? AND role=?",
                                    [(uid, role) for role in selected])

    def wanted(self, uid):
        mode = self.profile(uid)["mode"]
        earned = self.earned(uid)
        for role in reversed(AWARDS):
            if role in earned and (mode == "all" or (mode == "selected" and earned[role])):
                return {role}
        return set()


def group_channel(channel):
    return (isinstance(channel, discord.TextChannel) and channel.id == CHANNEL
            and channel.guild.id == MAIN_GUILD_ID)


async def allowed(i):
    # Discord manages access. Scope controls to this server and channel only.
    if group_channel(i.channel):
        return True
    await i.response.send_message("This control is only available in the private group.", ephemeral=True)
    return False


class PrivateView(discord.ui.View):
    async def interaction_check(self, interaction):
        return await allowed(interaction)


class CheckIn(discord.ui.Modal, title="Update your totals"):
    def __init__(self, cog, uid):
        super().__init__()
        self.cog = cog
        row = cog.records.profile(uid)
        self.revision = row["revision"]
        self.days = discord.ui.TextInput(label="Consecutive alcohol-free days", required=False,
                                         placeholder=f"Last reported: {row['days']}", max_length=5)
        self.add_item(self.days)
        self.beers = discord.ui.TextInput(label="Running total of 0% beers",
                                          placeholder=f"Last reported: {row['beers']}",
                                          required=False, max_length=5)
        self.add_item(self.beers)

    async def on_submit(self, i):
        if not await allowed(i):
            return
        values = [self.days.value, self.beers.value]
        if any(v and not v.isdecimal() for v in values):
            return await i.response.send_message("Please use whole numbers only.", ephemeral=True)
        await self.cog.save(i, self.revision, *(int(v) if v else None for v in values))


class Review(discord.ui.Modal, title="Share an alcohol-free drink review"):
    def __init__(self):
        super().__init__()
        self.drink = discord.ui.TextInput(max_length=100)
        self.notes = discord.ui.TextInput(style=discord.TextStyle.long, max_length=1500)
        self.add_item(discord.ui.Label(text="Drink", component=self.drink))
        self.add_item(discord.ui.Label(text="What did you think?", component=self.notes))
        self.photo = discord.ui.FileUpload(required=False, min_values=0, max_values=1)
        self.add_item(discord.ui.Label(text="Optional image", component=self.photo))

    async def on_submit(self, i):
        if not await allowed(i):
            return
        await i.response.defer(ephemeral=True, thinking=True)
        embed = discord.Embed(title=self.drink.value, description=self.notes.value,
                              color=discord.Color.dark_green())
        embed.set_author(name=f"Alcohol-free review • {i.user.display_name}")
        files = []
        try:
            if self.photo.values:
                photo = self.photo.values[0]
                ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp",
                       "image/gif": "gif"}.get(photo.content_type)
                if not ext or not photo.width or photo.size > i.guild.filesize_limit:
                    return await i.followup.send("Choose a smaller JPEG, PNG, GIF or WebP image.", ephemeral=True)
                files.append(await photo.to_file(filename=f"review.{ext}"))
                embed.set_image(url=f"attachment://review.{ext}")
            await i.channel.send(embed=embed, files=files, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await i.followup.send("Couldn't share your review. Please try again.", ephemeral=True)
        await i.followup.send("Review shared with the group.", ephemeral=True)


class AwardControls(PrivateView):
    def __init__(self, cog, uid):
        super().__init__()
        self.cog = cog
        earned = cog.records.earned(uid)
        if earned:
            menu = discord.ui.Select(
                placeholder="Show the highest of your choices…", max_values=len(earned),
                options=[discord.SelectOption(label=AWARDS[r][2], value=str(r), default=bool(earned[r]))
                         for r in reversed(AWARDS) if r in earned],
            )

            async def choose(i):
                await cog.change(i, "selected", set(map(int, menu.values)))

            menu.callback = choose
            self.add_item(menu)

    @discord.ui.button(label="Auto-show highest award", style=discord.ButtonStyle.success)
    async def enable(self, i, button):
        await self.cog.change(i, "all")

    @discord.ui.button(label="Hide all awards")
    async def disable(self, i, button):
        await self.cog.change(i, "off")


class Reset(PrivateView):
    def __init__(self, cog, revision):
        super().__init__()
        self.cog = cog
        self.revision = revision

    @discord.ui.button(label="Confirm reset", style=discord.ButtonStyle.danger)
    async def confirm(self, i, button):
        await self.cog.save(i, self.revision, 0, None, reset=True)


def can_manage_stats(user):
    return user.guild_permissions.administrator or user.get_role(ADMIN_ROLE_ID) is not None


class ConfirmStats(PrivateView):
    def __init__(self, cog, actor_id, member, revision, days, beers):
        super().__init__(timeout=120)
        self.cog = cog
        self.actor_id = actor_id
        self.member = member
        self.revision = revision
        self.days = days
        self.beers = beers

    @discord.ui.button(label="Confirm changes", style=discord.ButtonStyle.danger)
    async def confirm(self, i, button):
        if i.user.id != self.actor_id or not can_manage_stats(i.user):
            return await i.response.send_message("You cannot confirm this change.", ephemeral=True)
        await i.response.defer()
        warning = ""
        async with self.cog.lock:
            try:
                self.cog.records.record(self.member.id, self.revision, self.days, self.beers,
                                        datetime.now(LONDON).date(), correction=True)
            except ValueError:
                return await i.edit_original_response(
                    content="These totals changed. Run /zerostats again to review the latest figures.", view=None)
            if self.cog.records.profile(self.member.id)["mode"] != "off":
                warning = await self.cog.sync_roles(self.member)
        if not await self.cog.refresh(i.channel):
            warning += "\nUse /thezeroboard to post the updated standings."
        await i.edit_original_response(
            content=f"Saved for {self.member.mention} • {self.days} days · {self.beers} beers.{warning}",
            view=None, allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Cancel")
    async def cancel(self, i, button):
        await i.response.edit_message(content="Cancelled. No totals changed.", view=None)


class Board(PrivateView):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Submit stats", custom_id="zero:stats", style=discord.ButtonStyle.success)
    async def stats(self, i, button):
        await i.response.send_modal(CheckIn(self.cog, i.user.id))

    @discord.ui.button(label="Reset streak", custom_id="zero:reset")
    async def reset(self, i, button):
        row = self.cog.records.profile(i.user.id)
        await i.response.send_message(
            "Start again at zero days? Your achievements and beer total stay with you. "
            "There’s no announcement.", view=Reset(self.cog, row["revision"]), ephemeral=True)

    @discord.ui.button(label="Review a drink", custom_id="zero:review")
    async def review(self, i, button):
        await i.response.send_modal(Review())

    @discord.ui.button(label="Award roles", custom_id="zero:roles", row=1)
    async def roles(self, i, button):
        mode = self.cog.records.profile(i.user.id)["mode"]
        await i.response.send_message(
            f"Public award • **{MODES[mode]}**\n"
            "Auto-show displays your highest award across both categories, including future unlocks. "
            "Choose a shortlist to display only its highest award. Hiding keeps your achievements.",
            view=AwardControls(self.cog, i.user.id), ephemeral=True)

    @discord.ui.button(label="My achievements", custom_id="zero:progress", row=1)
    async def progress(self, i, button):
        row = self.cog.records.profile(i.user.id)
        earned = self.cog.records.earned(i.user.id)
        embed = discord.Embed(title="Your Zero Regiment record", color=discord.Color.dark_green())
        for key, title in (("days", "🎖️ Consecutive days"), ("beers", "🍺 Total 0% beers")):
            lines = []
            for role, (metric, target, name) in AWARDS.items():
                if metric == key:
                    status = "✅ Earned" if role in earned else f"{target - row[key]} to go"
                    lines.append(f"{name} ({target}) · {status}")
            embed.add_field(name=f"{title} · {row[key]}", value="\n".join(lines), inline=False)
        await i.response.send_message(embed=embed, ephemeral=True)


class ZeroRegiment(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.records = Records(data_path("zero_regiment.db"))
        self.lock = asyncio.Lock()
        self.board = Board(self)
        self.board_lock = asyncio.Lock()

    async def cog_load(self):
        self.bot.add_view(self.board)
        self.weekly.start()

    def cog_unload(self):
        self.weekly.cancel()
        self.board.stop()
        self.records.db.close()

    async def sync_roles(self, member):
        wanted = self.records.wanted(member.id)
        db = self.records.db
        with db:
            db.execute("INSERT OR IGNORE INTO pending VALUES (?)", (member.id,))
        try:
            current = await member.guild.fetch_member(member.id)
            held = {role.id for role in current.roles} & AWARDS.keys()
            for rid in held - wanted:
                await current.remove_roles(discord.Object(id=rid), reason="Member role preferences")
            for rid in wanted - held:
                await current.add_roles(discord.Object(id=rid), reason="Member role preferences")
        except discord.HTTPException:
            return "\nSome public roles could not be updated. I'll retry automatically. Please contact staff if this continues."
        with db:
            db.execute("DELETE FROM pending WHERE uid=?", (member.id,))
        return ""

    async def change(self, i, mode, selected=None):
        await i.response.defer()
        async with self.lock:
            self.records.preferences(i.user.id, mode, selected)
            warning = await self.sync_roles(i.user)
        await i.edit_original_response(content=f"Public award • {MODES[mode]}.{warning}", view=None)

    async def save(self, i, revision, days, beers, reset=False):
        await i.response.defer(ephemeral=True, thinking=True)
        uid = i.user.id
        async with self.lock:
            try:
                new = self.records.record(uid, revision, days, beers, datetime.now(LONDON).date())
            except ValueError as error:
                return await i.followup.send(str(error), ephemeral=True)
            row = self.records.profile(uid)
            message = ("Streak reset privately. Every new start counts." if reset else
                       f"Saved • {row['days']} days · {row['beers']} alcohol-free beers.")
            view = None
            if new:
                message += "\n🎖️ Unlocked " + ", ".join(AWARDS[r][2] for r in new)
                message += ".\nPublic awards are optional. Only the highest eligible award is shown."
                view = AwardControls(self, uid)
                if row["mode"] == "all":
                    message += await self.sync_roles(i.user)
        if not await self.refresh(i.channel):
            message += "\nYour stats are saved. Use /thezeroboard to post a fresh board."
        if view:
            await i.followup.send(message, view=view, ephemeral=True)
        else:
            await i.followup.send(message, ephemeral=True)

    def standings(self, channel):
        rows = []
        for row in self.records.db.execute("SELECT * FROM members WHERE revision>0"):
            member = channel.guild.get_member(row["uid"])
            if member and channel.permissions_for(member).view_channel:
                rows.append((row, discord.utils.escape_markdown(member.display_name)))
        embed = discord.Embed(
            title=BOARD_TITLE,
            color=discord.Color.dark_green(),
            description="Join in at your own pace. Check-ins update the latest board automatically. "
                        "Blank fields stay unchanged. Reviews are shared here. Award roles are public and opt-in.")
        for key, title in (("days", "🎖️ Alcohol-free days"), ("beers", "🍺 Total 0% beers")):
            ranked = sorted(((r[key], name) for r, name in rows if r[key]), reverse=True)
            lines = [f"**{n}.** {name} · **{value}**" for n, (value, name) in enumerate(ranked[:10], 1)]
            embed.add_field(name=title, value="\n".join(lines) or "No check-ins yet.", inline=False)
        embed.set_footer(text="7DR • Top 10 by last reported totals • Mondays at 09:00 UK")
        return embed

    def remember_board(self, message):
        with self.records.db as db:
            db.execute("INSERT OR REPLACE INTO latest_board VALUES (?, ?)", (CHANNEL, message.id))

    async def refresh(self, channel):
        if not group_channel(channel):
            return False
        async with self.board_lock:
            try:
                row = self.records.db.execute(
                    "SELECT message FROM latest_board WHERE channel=?", (CHANNEL,)
                ).fetchone()
                if row:
                    message = await channel.fetch_message(row["message"])
                else:
                    # Boards posted before message IDs were recorded still have persistent buttons.
                    async for message in channel.history(limit=200):
                        if (message.author.id == self.bot.user.id and message.embeds
                                and message.embeds[0].title == BOARD_TITLE
                                and any(getattr(item, "custom_id", None) == "zero:stats"
                                        for action in message.components
                                        for item in getattr(action, "children", ()))):
                            self.remember_board(message)
                            break
                    else:
                        return False
                await self.send_board(channel, message=message)
                return True
            except discord.HTTPException:
                LOG.warning("Could not refresh the latest Zero Regiment board.", exc_info=True)
                return False

    async def post(self, channel):
        async with self.board_lock:
            self.remember_board(await self.send_board(channel))

    async def send_board(self, channel, *, message=None):
        embed = self.standings(channel)
        mentions = discord.AllowedMentions.none()
        if BOARD_IMAGE.is_file() and channel.permissions_for(channel.guild.me).attach_files:
            with closing(discord.File(BOARD_IMAGE, filename=IMAGE_NAME)) as artwork:
                embed.set_image(url=f"attachment://{artwork.filename}")
                if message is not None:
                    # An embedded image can be absent from the fetched attachment list.
                    # Replace it with one fresh upload, leaving the buttons untouched.
                    return await message.edit(embed=embed, attachments=[artwork], allowed_mentions=mentions)
                return await channel.send(embed=embed, file=artwork, view=self.board,
                                          allowed_mentions=mentions)
        LOG.warning("Cannot upload Zero Regiment artwork. Check the PNG and Attach Files permission.")
        if message is not None:
            if message.embeds and message.embeds[0].image.url:
                embed.set_image(url=message.embeds[0].image.url)
            return await message.edit(embed=embed, allowed_mentions=mentions)
        return await channel.send(embed=embed, view=self.board, allowed_mentions=mentions)

    @app_commands.command(name="zerostats", description="Staff • Correct or reset a member's Zero Regiment totals")
    @app_commands.guilds(discord.Object(id=MAIN_GUILD_ID))
    @app_commands.describe(member="Member whose totals need correcting",
                           days="New consecutive day count. Omit to keep the current count.",
                           beers="New total of 0% beers. Omit to keep the current total.",
                           reset="Set both totals to zero and retain achievements")
    async def zerostats(self, interaction: discord.Interaction, member: discord.Member,
                        days: app_commands.Range[int, 0, 99999] | None = None,
                        beers: app_commands.Range[int, 0, 99999] | None = None,
                        reset: bool = False):
        if not await allowed(interaction):
            return
        reply = interaction.response.send_message
        if not can_manage_stats(interaction.user):
            return await reply("Only 7DR or Discord administrators can change totals.", ephemeral=True)
        if member.bot:
            return await reply("Choose a member account.", ephemeral=True)
        if reset and (days is not None or beers is not None):
            return await reply("Use reset on its own, or enter new totals.", ephemeral=True)
        if reset:
            days = beers = 0
        if days is None and beers is None:
            return await reply("Enter days, beers, or choose reset.", ephemeral=True)
        row = self.records.profile(member.id)
        days = row["days"] if days is None else days
        beers = row["beers"] if beers is None else beers
        await reply(
            f"Update {member.mention}?\nDays • {row['days']} → **{days}**\n"
            f"0% beers • {row['beers']} → **{beers}**\n"
            "Earned awards and display preferences stay saved. The latest board will update.",
            view=ConfirmStats(self, interaction.user.id, member, row["revision"], days, beers),
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="thezeroboard", description="Post the current Zero Regiment leaderboard")
    @app_commands.guilds(discord.Object(id=MAIN_GUILD_ID))
    async def thezeroboard(self, interaction: discord.Interaction):
        if await allowed(interaction):
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                await self.post(interaction.channel)
            except discord.HTTPException:
                return await interaction.followup.send("Couldn't post the board. Please contact staff.", ephemeral=True)
            await interaction.followup.send("Board posted.", ephemeral=True)

    @tasks.loop(minutes=1)
    async def weekly(self):
        channel = self.bot.get_channel(CHANNEL)
        if not group_channel(channel):
            return
        guild = channel.guild
        db = self.records.db
        for uid, in db.execute("SELECT uid FROM pending").fetchall():
            member = guild.get_member(uid)
            if member:
                async with self.lock:
                    await self.sync_roles(member)
        try:
            now = datetime.now(LONDON)
            monday = now.date().isoformat()
            if now.weekday() == 0 and now.hour >= 9 and not db.execute(
                "SELECT 1 FROM boards WHERE monday=?", (monday,)
            ).fetchone():
                await self.post(channel)
                with db:
                    db.execute("INSERT INTO boards VALUES (?)", (monday,))
        except discord.HTTPException:
            LOG.exception("Could not post the Zero Regiment board")

    @weekly.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()
        channel = self.bot.get_channel(CHANNEL)
        if group_channel(channel):
            # Convert existing multi-role displays through the normal retry queue.
            with self.records.db as db:
                for uid, in db.execute("SELECT uid FROM members WHERE mode != 'off'").fetchall():
                    member = channel.guild.get_member(uid)
                    if member and {r.id for r in member.roles} & AWARDS.keys() != self.records.wanted(uid):
                        db.execute("INSERT OR IGNORE INTO pending VALUES (?)", (uid,))
            await self.refresh(channel)


async def setup(bot):
    await bot.add_cog(ZeroRegiment(bot))

