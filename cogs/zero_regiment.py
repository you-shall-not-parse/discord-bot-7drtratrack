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
from cogs.reaction_roles import ZERO_ROLE_ID
from data_paths import data_path

CHANNEL = 1587148390238789766
ADMIN_ROLE_ID = 1213495462632361994
BOARD_IMAGE = Path(__file__).resolve().parents[1] / "data" / "Zero Regiment Desert Service Awards.png"
LONDON = ZoneInfo("Europe/London")
LOG = logging.getLogger(__name__)
# Role IDs are stable achievement keys, independent of display preferences.
AWARDS = {
    1587151376004284617: ("days", 7, "Patrol Ribbon"),
    1587151412553318410: ("days", 30, "Campaign Star"),
    1587151435559211059: ("days", 90, "Endurance Medal"),
    1587151459731116133: ("days", 180, "Iron Cross of Endurance"),
    1587151216176275607: ("beers", 50, "Designated Marksman"),
    1587151301798666411: ("beers", 100, "Boozeless Brigadier"),
    1587151362586714213: ("beers", 200, "Zero Percent Hero"),
}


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
            CREATE TABLE IF NOT EXISTS pending(uid INTEGER PRIMARY KEY);
        """)

    def profile(self, uid):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO members(uid) VALUES (?)", (uid,))
        return self.db.execute("SELECT * FROM members WHERE uid=?", (uid,)).fetchone()

    def earned(self, uid):
        return dict(self.db.execute("SELECT role, selected FROM awards WHERE uid=?", (uid,)))

    def record(self, uid, revision, days, beers, today):
        old = self.profile(uid)
        if revision != old["revision"]:
            raise ValueError("Your figures have changed. Please reopen the form.")
        if days is None and beers is None:
            raise ValueError("Enter at least one total.")
        if beers is not None and (today.year != 2027 or not old["beers"] <= beers <= 99999):
            raise ValueError("Enter a 2027 beer total at least as high as your previous total during 2027.")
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
        return {role for role, selected in self.earned(uid).items()
                if mode == "all" or (mode == "selected" and selected)}


def group_channel(channel):
    return (isinstance(channel, discord.TextChannel) and channel.id == CHANNEL
            and channel.guild.id == MAIN_GUILD_ID)


def extra_grants(channel):
    guild = channel.guild
    grants = {}
    for target, overwrite in channel.overwrites.items():
        if overwrite.view_channel is not True or target.id in (ZERO_ROLE_ID, guild.me.id):
            continue
        if isinstance(target, discord.Role) and (
            target.id == ADMIN_ROLE_ID or target.permissions.administrator or target == guild.self_role
        ):
            continue
        if isinstance(target, discord.Member) and target.guild_permissions.administrator:
            continue
        grants[target] = overwrite
    return grants


def private(channel):
    return (group_channel(channel)
            and channel.overwrites_for(channel.guild.default_role).view_channel is False
            and not extra_grants(channel))


class RepairAccess(discord.ui.View):
    def __init__(self, grants):
        super().__init__(timeout=120)
        self.ids = {target.id for target in grants}

    @discord.ui.button(label="Clear listed View Channel grants", style=discord.ButtonStyle.danger)
    async def confirm(self, i, button):
        if not group_channel(i.channel) or not i.user.guild_permissions.administrator:
            return await i.response.send_message("Administrator access required.", ephemeral=True)
        await i.response.defer()
        try:
            channel = await i.guild.fetch_channel(CHANNEL)
            grants = extra_grants(channel)
            if {target.id for target in grants} != self.ids:
                return await i.edit_original_response(
                    content="Permissions changed. Run /thezeroboard again to review them.", view=None)
            for target, overwrite in grants.items():
                if not isinstance(target, (discord.Role, discord.Member)):
                    continue
                overwrite.view_channel = None
                await channel.set_permissions(
                    target, overwrite=None if overwrite.is_empty() else overwrite,
                    reason=f"Private channel access confirmed by administrator {i.user.id}")
            verified = await i.guild.fetch_channel(CHANNEL)
        except discord.HTTPException:
            message = "Couldn't verify all changes. Check Manage Roles and run /thezeroboard again."
        else:
            message = ("Privacy check passed. Members can now use /thezeroboard."
                       if private(verified) else "Check remaining View Channel grants in channel settings.")
        await i.edit_original_response(content=message, view=None)


async def allowed(i):
    if (private(i.channel) and i.user.get_role(ZERO_ROLE_ID)
            and i.channel.permissions_for(i.user).view_channel):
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
        self.beers = None
        if datetime.now(LONDON).year == 2027:
            self.beers = discord.ui.TextInput(label="Total 0% beers in 2027 (not the increase)",
                                              placeholder=f"Last reported: {row['beers']}",
                                              required=False, max_length=5)
            self.add_item(self.beers)

    async def on_submit(self, i):
        if not await allowed(i):
            return
        values = [self.days.value, self.beers.value if self.beers else ""]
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
                placeholder="Show only the awards you choose…", max_values=len(earned),
                options=[discord.SelectOption(label=AWARDS[r][2], value=str(r), default=bool(selected))
                         for r, selected in earned.items()],
            )

            async def choose(i):
                await cog.change(i, "selected", set(map(int, menu.values)))

            menu.callback = choose
            self.add_item(menu)

    @discord.ui.button(label="Show all & future awards", style=discord.ButtonStyle.success)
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
            f"Public roles are set to **{mode}**. Show all to include future awards, "
            "or select individual unlocked awards to display only those. Hiding keeps your achievements.",
            view=AwardControls(self.cog, i.user.id), ephemeral=True)

    @discord.ui.button(label="My achievements", custom_id="zero:progress", row=1)
    async def progress(self, i, button):
        row = self.cog.records.profile(i.user.id)
        earned = self.cog.records.earned(i.user.id)
        embed = discord.Embed(title="Your Zero Regiment record", color=discord.Color.dark_green())
        for key, title in (("days", "🎖️ Consecutive days"), ("beers", "🍺 0% beers in 2027")):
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
        self.last_blockers = None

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
            if current.get_role(ZERO_ROLE_ID):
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
        await i.edit_original_response(content=f"Public award settings saved ({mode}).{warning}", view=None)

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
                       f"Saved • {row['days']} days · {row['beers']} alcohol-free beers in 2027.")
            view = None
            if new:
                message += "\n🎖️ Unlocked " + ", ".join(AWARDS[r][2] for r in new)
                message += ".\nPublic roles are optional. Choose which to show below."
                view = AwardControls(self, uid)
                if row["mode"] == "all":
                    message += await self.sync_roles(i.user)
        if view:
            await i.followup.send(message, view=view, ephemeral=True)
        else:
            await i.followup.send(message, ephemeral=True)

    async def post(self, channel):
        rows = []
        for row in self.records.db.execute("SELECT * FROM members WHERE revision>0"):
            member = channel.guild.get_member(row["uid"])
            if member and member.get_role(ZERO_ROLE_ID):
                rows.append((row, discord.utils.escape_markdown(member.display_name)))
        embed = discord.Embed(
            title="🟢 The Zero Regiment • Weekly leaderboard",
            color=discord.Color.dark_green(), timestamp=discord.utils.utcnow(),
            description="Join in at your own pace. Submit your current totals to appear on the next board. "
                        "Blank fields stay unchanged. Reviews are shared here. Award roles are public and opt-in.")
        for key, title in (("days", "🎖️ Alcohol-free days"), ("beers", "🍺 0% beers · 2027")):
            ranked = sorted(((r[key], name) for r, name in rows if r[key]), reverse=True)
            lines = [f"**{n}.** {name} · **{value}**" for n, (value, name) in enumerate(ranked[:10], 1)]
            embed.add_field(name=title, value="\n".join(lines) or "No check-ins yet.", inline=False)
        embed.set_footer(text="7DR • Top 10 by last reported totals • Mondays at 09:00 UK")
        if BOARD_IMAGE.is_file() and channel.permissions_for(channel.guild.me).attach_files:
            with closing(discord.File(BOARD_IMAGE, filename="zero-regiment-awards.png")) as artwork:
                embed.set_image(url=f"attachment://{artwork.filename}")
                await channel.send(embed=embed, file=artwork, view=self.board,
                                   allowed_mentions=discord.AllowedMentions.none())
        else:
            LOG.warning("Posting without Zero Regiment artwork. Check the PNG and Attach Files permission.")
            await channel.send(embed=embed, view=self.board, allowed_mentions=discord.AllowedMentions.none())

    @app_commands.command(name="thezeroboard", description="Post the current Zero Regiment leaderboard")
    @app_commands.guilds(discord.Object(id=MAIN_GUILD_ID))
    async def thezeroboard(self, interaction: discord.Interaction):
        channel = interaction.channel
        if (group_channel(channel) and interaction.user.guild_permissions.administrator
                and channel.overwrites_for(channel.guild.default_role).view_channel is False):
            grants = extra_grants(channel)
            if grants:
                targets = [getattr(t, "mention", str(t.id)) for t in grants]
                listing = ", ".join(targets)
                can_repair = len(listing) <= 1500 and all(
                    isinstance(t, (discord.Role, discord.Member)) for t in grants)
                return await interaction.response.send_message(
                    "Posting paused. Extra View Channel grants apply to " + listing[:1500] +
                    (". Clearing these grants may remove access. Other permissions stay unchanged."
                     if can_repair else ". Review all grants in channel settings."),
                    ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
                    view=RepairAccess(grants) if can_repair else None)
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
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != MAIN_GUILD_ID:
            return
        guild = channel.guild
        db = self.records.db
        for uid, in db.execute("SELECT uid FROM pending").fetchall():
            member = guild.get_member(uid)
            if member:
                async with self.lock:
                    await self.sync_roles(member)
        role = guild.get_role(ZERO_ROLE_ID)
        if not role:
            return
        try:
            everyone = channel.overwrites_for(guild.default_role)
            if everyone.view_channel is not False:
                if not guild.me.guild_permissions.administrator:
                    bot_access = channel.overwrites_for(guild.me)
                    bot_access.view_channel = True
                    await channel.set_permissions(guild.me, overwrite=bot_access)
                everyone.view_channel = False
                await channel.set_permissions(guild.default_role, overwrite=everyone)
                channel = await guild.fetch_channel(CHANNEL)
            access = channel.overwrites_for(role)
            if not (access.view_channel and access.send_messages and access.read_message_history):
                access.view_channel = access.send_messages = access.read_message_history = True
                await channel.set_permissions(role, overwrite=access)
            if not private(channel):
                blockers = sorted(target.id for target in extra_grants(channel))
                if blockers != self.last_blockers:
                    LOG.warning("Zero Regiment posting paused. Extra View Channel target IDs: %s. "
                                "An administrator can review /thezeroboard in channel %s.", blockers, CHANNEL)
                    self.last_blockers = blockers
                return
            self.last_blockers = None
            now = datetime.now(LONDON)
            monday = now.date().isoformat()
            if now.weekday() == 0 and now.hour >= 9 and not db.execute(
                "SELECT 1 FROM boards WHERE monday=?", (monday,)
            ).fetchone():
                await self.post(channel)
                with db:
                    db.execute("INSERT INTO boards VALUES (?)", (monday,))
        except discord.HTTPException:
            LOG.exception("Could not configure or post the Zero Regiment board")

    @weekly.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(ZeroRegiment(bot))

