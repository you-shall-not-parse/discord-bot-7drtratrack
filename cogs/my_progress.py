"""7DR My Performance panel and staff-reviewed T17 changes."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from pathlib import Path

import discord
from discord.ext import commands

import hll_ratings
from clan_t17_lookup import ClanT17Lookup
from cogs.t17_role_index import INDEX_CHANNEL_ID, SYNC_NOTIFICATION_CHANNEL_ID
from cogs.t17_role_vips import ROLE_NAME
from cogs.t17lookup import _can_manage_t17
from config import MAIN_GUILD_ID
from data_paths import data_path
from state_io import atomic_json_dump

CHANNEL = 1586760356104114176
PROGRESS_URL = "https://hllfrontline.com/?view=my-performance"
STATE = Path(data_path("my_progress_state.json"))
QUIET = discord.AllowedMentions.none()
log = logging.getLogger(__name__)
RATING_NOTE = ("HLL Records plans to replace H-Score with Win ELO. "
               "Current ratings don’t fully reflect what armour crews contribute.")


def trained(member):
    return member is not None and member.guild.id == MAIN_GUILD_ID and any(r.name == ROLE_NAME for r in member.roles)


def current_id(mapping, uid):
    override = mapping["manual_overrides"].get(f"{MAIN_GUILD_ID}:{uid}", {})
    entry = mapping["resolved_members"].get(f"{MAIN_GUILD_ID}:{ROLE_NAME}:{uid}", {})
    return str(override.get("t17_id") or entry.get("t17_id") or "").strip().lower()


def taken(mapping, uid, pid):
    for key, entry in mapping["manual_overrides"].items():
        if key.startswith(f"{MAIN_GUILD_ID}:") and key != f"{MAIN_GUILD_ID}:{uid}" and str(entry.get("t17_id")).lower() == pid:
            return True
    return any(
        entry.get("guild_id") == MAIN_GUILD_ID and entry.get("user_id") != uid
        and str(entry.get("t17_id")).lower() == pid
        for entry in mapping["resolved_members"].values()
    )


def panel_embed(members, mapping):
    missing = sorted((m for m in members if not current_id(mapping, m.id)), key=lambda m: m.display_name.casefold())
    embed = discord.Embed(
        title="My Performance", url=PROGRESS_URL, color=0xA8AD73,
        description="Select your Discord name at the top of HLL Frontline to see your match history, "
                    "rating trends and verified high scores.\n\n"
                    "**Missing a link or seeing the wrong stats?** Submit the 32-character player ID "
                    "at the end of your HLL Records profile URL for staff review.",
    )
    pin = os.getenv("APPPIN", "")
    if len(pin) >= 8 and pin != os.getenv("FRONTLINE_ADMIN_PIN", "").strip():
        embed.add_field(name="Website PIN · keep within 7DR", value=f"`{pin}`", inline=False)
    embed.add_field(name="About the ratings", value=RATING_NOTE, inline=False)
    embed.add_field(name="Basic Trained", value=f"{len(members)-len(missing)} of {len(members)} linked")
    embed.add_field(name="Missing T17 ID", value=str(len(missing)))
    # Discord mentions display current names. Suppress notifications on every send/edit.
    for offset in range(0, min(160, len(missing)), 40):
        group = missing[offset:offset+40]
        embed.add_field(name="Awaiting a link" if not offset else "Continued",
                        value=" ".join(m.mention for m in group), inline=False)
    if len(missing) > 160:
        embed.add_field(name="Full list", value=f"Open the T17 Member Index in <#{INDEX_CHANNEL_ID}>.", inline=False)
    embed.set_footer(text="HLL Records updates daily at 23:50 UK time • Select My Performance for a private summary")
    return embed


class LinkModal(discord.ui.Modal, title="Link my HLL account"):
    player = discord.ui.TextInput(label="T17 player ID or HLL Records profile URL", min_length=32, max_length=180)

    def __init__(self, cog):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction):
        raw = self.player.value.strip()
        match = re.fullmatch(r"(?:https://(?:www\.)?hllrecords\.com/profiles/)?([a-f0-9]{32})/?", raw, re.I)
        if not match:
            await interaction.response.send_message("Enter the 32 hexadecimal characters from your HLL Records profile URL.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await self.cog.submit(interaction, match[1].lower())
        except (discord.HTTPException, OSError):
            log.exception("Could not queue T17 request")
            result = "Could not queue your request. Please contact a T17 admin."
        await interaction.followup.send(result, ephemeral=True)


class ProgressView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog
        self.add_item(discord.ui.Button(label="Open website", url=PROGRESS_URL))

    async def interaction_check(self, interaction):
        if interaction.channel_id == CHANNEL and trained(interaction.user):
            return True
        await interaction.response.send_message("This panel is available to 7DR Basic Trained members.", ephemeral=True)
        return False

    @discord.ui.button(label="My Performance", style=discord.ButtonStyle.success, custom_id="7dr:progress:ratings")
    async def ratings(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            row = await asyncio.to_thread(hll_ratings.member_rating, interaction.user.id)
        except Exception:
            log.exception("Could not read HLL Records member rating")
            await interaction.followup.send("Saved ratings are temporarily unavailable.", ephemeral=True)
            return
        if row is None:
            await interaction.followup.send("No saved ratings yet. Check My T17 status and wait for the next daily update.", ephemeral=True)
            return
        embed = discord.Embed(title=discord.utils.escape_markdown(row["name"]), colour=0xA8AD73,
                              description=f"HLL Records · {row['day']} · {row['status'].capitalize()} infantry rating")
        for key, title in (("hscore", "H-Score"), ("clan_rank", "7DR rank"), ("elo", "Infantry Kill ELO"), ("rank", "Global infantry rank"),
                           ("hscore_gain", "Monthly H-Score"), ("elo_gain", "Monthly ELO"), ("rank_gain", "Places gained")):
            value = row[key]
            label = "—" if value is None else format(value, "+,.2f" if key.endswith("_gain") else ",.2f").rstrip("0").rstrip(".")
            embed.add_field(name=title, value=label)
        embed.add_field(name="7DR tier", value=row["tier"] or "—")
        embed.set_footer(text=RATING_NOTE)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @discord.ui.button(label="My T17 status", custom_id="7dr:progress:status")
    async def status(self, interaction, button):
        uid = interaction.user.id
        pid = current_id(self.cog.lookup.load_mapping(), uid)
        text = f"Your linked player ID is `{pid}`." if pid else "No T17 ID is linked yet."
        if str(uid) in self.cog.pending:
            text += " Your submission is awaiting staff review."
        elif decision := self.cog.state.get("decisions", {}).get(str(uid)):
            text += f" Last submission: {decision}."
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=QUIET)

    @discord.ui.button(label="Submit or correct T17 ID", style=discord.ButtonStyle.primary, custom_id="7dr:progress:submit")
    async def submit(self, interaction, button):
        await interaction.response.send_modal(LinkModal(self.cog))


class ReviewView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    async def interaction_check(self, interaction):
        if (interaction.guild_id == MAIN_GUILD_ID and interaction.channel_id == SYNC_NOTIFICATION_CHANNEL_ID
                and _can_manage_t17(interaction)):
            return True
        await interaction.response.send_message("Only T17 admins can review these requests.", ephemeral=True)
        return False

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success, custom_id="7dr:progress:approve")
    async def approve(self, interaction, button):
        await self.cog.review(interaction, True)

    @discord.ui.button(label="Reject", style=discord.ButtonStyle.danger, custom_id="7dr:progress:reject")
    async def reject(self, interaction, button):
        await self.cog.review(interaction, False)


class MyPerformance(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.lookup = ClanT17Lookup()
        self.lock = asyncio.Lock()
        self.publish_lock = asyncio.Lock()
        try:
            self.state = json.loads(STATE.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.state = {}
        self.pending = self.state.setdefault("pending", {})
        self.view = ProgressView(self)
        self.review_view = ReviewView(self)

    async def cog_load(self):
        self.bot.add_view(self.view)
        self.bot.add_view(self.review_view)

    def cog_unload(self):
        self.view.stop()
        self.review_view.stop()

    @commands.Cog.listener()
    async def on_ready(self):
        await self.publish()

    @commands.Cog.listener()
    async def on_t17_index_updated(self):
        await self.publish()

    async def publish(self):
        async with self.publish_lock:
            guild = self.bot.get_guild(MAIN_GUILD_ID)
            if not guild or not guild.chunked or guild.unavailable:
                return
            roles = [role for role in guild.roles if role.name == ROLE_NAME]
            if len(roles) != 1:
                return
            try:
                channel = guild.get_channel_or_thread(CHANNEL) or await self.bot.fetch_channel(CHANNEL)
                if channel.guild.id != MAIN_GUILD_ID:
                    return
                embed = panel_embed(roles[0].members, self.lookup.load_mapping())
                if mid := self.state.get("message_id"):
                    try:
                        await channel.get_partial_message(mid).edit(embed=embed, view=self.view, allowed_mentions=QUIET)
                        return
                    except discord.NotFound as exc:
                        if exc.code != 10008:
                            raise
                msg = await channel.send(embed=embed, view=self.view, allowed_mentions=QUIET)
                self.state["message_id"] = msg.id
                atomic_json_dump(STATE, self.state)
            except (discord.HTTPException, OSError):
                log.exception("Could not update My Performance channel %s", CHANNEL)

    async def submit(self, interaction, pid):
        member = interaction.user
        if interaction.channel_id != CHANNEL or not trained(member):
            return "Only Basic Trained members can submit their own ID."
        async with self.lock:
            key = str(member.id)
            if key in self.pending:
                return "You already have a request awaiting review."
            mapping = self.lookup.load_mapping()
            previous = current_id(mapping, member.id)
            if previous == pid:
                return "That ID is already linked to you."
            if taken(mapping, member.id, pid) or any(p["pid"] == pid for p in self.pending.values()):
                return "That ID is already linked or under review. Please contact a T17 admin."
            channel = self.bot.get_channel(SYNC_NOTIFICATION_CHANNEL_ID) or await self.bot.fetch_channel(SYNC_NOTIFICATION_CHANNEL_ID)
            if channel.guild.id != MAIN_GUILD_ID:
                return "Review channel unavailable. Contact a T17 admin."
            embed = discord.Embed(title="T17 link request", color=0xD96E42,
                                  description=f"{member.mention} (`{member.id}`)\n"
                                              f"Current ID: `{previous or 'Unlinked'}`\n"
                                              f"Requested ID: [`{pid}`](https://hllrecords.com/profiles/{pid})\n\n"
                                              "Verify ownership before approving. This changes the shared mapping and may grant server VIP.")
            msg = await channel.send(embed=embed, view=self.review_view, allowed_mentions=QUIET)
            self.pending[key] = dict(pid=pid, message_id=msg.id, previous=previous)
            atomic_json_dump(STATE, self.state)
        return "Sent to T17 admins for review. Check My T17 status for updates."

    async def review(self, interaction, approve):
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.lock:
            key = next((k for k, v in self.pending.items() if v["message_id"] == interaction.message.id), None)
            if not key:
                await interaction.followup.send("This request is already closed or unavailable.", ephemeral=True)
                return
            uid = int(key)
            if interaction.user.id == uid:
                await interaction.followup.send("Another T17 admin must review your request.", ephemeral=True)
                return
            item = self.pending[key]
            pid = item["pid"]
            member = interaction.guild.get_member(uid)
            decision = "Rejected"
            if approve:
                mapping = self.lookup.load_mapping()
                if (not trained(member) or current_id(mapping, uid) != item["previous"]
                        or taken(mapping, uid, pid)):
                    await interaction.followup.send(
                        "Approval blocked. Check membership and conflicting links. Reject this request if it is stale.", ephemeral=True)
                    return
                self.lookup.set_manual_override(MAIN_GUILD_ID, uid, pid, updated_by=interaction.user.id,
                                                linked_member=member, role_name=ROLE_NAME)
                decision = "Approved"
            del self.pending[key]
            self.state.setdefault("decisions", {})[key] = decision
            atomic_json_dump(STATE, self.state)

        result = f"{decision} by {interaction.user.mention}."
        try:
            await interaction.message.edit(content=result, view=None, allowed_mentions=QUIET)
        except discord.HTTPException:
            result += " Could not update the review message."
        if member:
            try:
                await member.send(f"Your 7DR T17 link request was {decision.lower()}.")
            except discord.HTTPException:
                result += " Could not DM the member."
        if approve:
            cog = self.bot.get_cog("T17Lookup")
            if not cog or await cog.refresh_override(member):
                result += " Link saved. Check the T17 index and roster refresh logs."
            await self.publish()
        await interaction.followup.send(result, ephemeral=True, allowed_mentions=QUIET)


async def setup(bot):
    await bot.add_cog(MyPerformance(bot))
