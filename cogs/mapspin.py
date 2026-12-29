"""Permanent and private map draws for the 7DR Discord server."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from time import monotonic

import discord
from discord import app_commands
from discord.ext import commands, tasks

from data_paths import data_path
from state_io import atomic_json_dump

from config import MAIN_GUILD_ID
from cogs.wardiary import WAR_DIARY_MIDPOINTS
from mapspin_art import choose, render

log = logging.getLogger(__name__)
# Keep the catalogue tied to the shipped TAF images, even if War Diary adds maps.
ALL_MAPS = (
    "Carentan", "Driel", "El Alamein", "Elsenborn Ridge", "Foy", "Hill 400",
    "Hurtgen Forest", "Juno Beach", "Kharkov", "Kursk", "Mortain", "Omaha Beach",
    "Purple Heart Lane", "Remagen", "Smolensk", "St. Marie Du Mont", "St. Mere Eglise",
    "Stalingrad", "Tobruk", "Utah Beach",
)
EXCLUDED = {"Stalingrad", "Driel", "Remagen", "Smolensk", "Tobruk", "El Alamein"}
TAF_MAPS = tuple(name for name in ALL_MAPS if name not in EXCLUDED)
GOLD = 0xF6C85F
PANEL_CHANNEL = 1587549283299627038
PANEL_STATE = Path(data_path("mapspin_state.json", ensure_dir=False))
DEFAULT_TEAMS = ("7DR", "Opponent")


def can_post(channel, member):
    permissions = channel.permissions_for(member)
    send = permissions.send_messages_in_threads if isinstance(channel, discord.Thread) else permissions.send_messages
    return permissions.view_channel and send and permissions.embed_links and permissions.attach_files


async def destination(interaction, channel_id):
    guild = interaction.guild
    if guild is None or guild.id != MAIN_GUILD_ID:
        return None
    channel = guild.get_channel_or_thread(channel_id)
    if channel is None:
        channel = await guild.fetch_channel(channel_id)
    if not isinstance(channel, (discord.TextChannel, discord.Thread)) or channel.guild.id != guild.id:
        return None
    if isinstance(channel, discord.Thread):
        if channel.archived or channel.locked:
            return None
        if channel.is_private():
            for member in (interaction.user, guild.me):
                if not channel.permissions_for(member).manage_threads:
                    await channel.fetch_member(member.id)
    return channel if can_post(channel, interaction.user) and can_post(channel, guild.me) else None


def result_embed(draw, author):
    embed = discord.Embed(title=draw.name, colour=GOLD)
    if draw.midpoint:
        embed.add_field(name="Midpoint", value=draw.midpoint, inline=False)
    for role, team in draw.assignments:
        embed.add_field(name=role, value=discord.utils.escape_markdown(team))
    embed.set_footer(text=f"7DR Map Spin  •  Requested by {author}")
    embed.set_image(url="attachment://result.png")
    return embed


class TeamNames(discord.ui.Modal, title="Set team names"):
    first = discord.ui.TextInput(label="First team", max_length=24)
    second = discord.ui.TextInput(label="Second team", max_length=24)

    def __init__(self, panel):
        super().__init__(timeout=300)
        self.panel = panel
        self.generation = panel.generation
        self.first.default, self.second.default = panel.teams

    async def on_submit(self, interaction):
        panel = self.panel
        if self.generation != panel.generation or panel.is_finished():
            return await interaction.response.send_message("This setup has ended. Open team names again.", ephemeral=True)
        if not await panel.interaction_check(interaction):
            return
        teams = tuple(" ".join(field.value.split()) for field in (self.first, self.second))
        if not all(teams) or teams[0].casefold() == teams[1].casefold():
            return await interaction.response.send_message("Enter two distinct team names.", ephemeral=True)
        panel.teams = teams
        await panel.update(interaction)


class SpinPanel(discord.ui.View):
    def __init__(self, owner_id, teams, channel_id, running):
        self.shared = owner_id is None
        super().__init__(timeout=None if self.shared else 600)
        self.generation = 0
        self.expires = 0
        self.home_id = channel_id
        self.home_teams = teams
        self.message = None
        self.owner_id = owner_id
        self.teams = teams
        self.channel_id = channel_id
        self.running = running
        self.maps.options = [discord.SelectOption(label=name, value=name) for name in ALL_MAPS]
        self.clear_setup()

    def clear_setup(self):
        self.generation += 1
        if self.shared:
            self.owner_id = None
        self.teams = self.home_teams
        self.channel_id = self.home_id
        self.custom = False
        self.selected = ()
        self.mid = self.sides = self.host = True
        self.started = False
        self.refresh()

    @property
    def pool(self):
        return self.selected if self.custom else TAF_MAPS

    def refresh(self):
        for button, active in ((self.taf, not self.custom), (self.custom_pool, self.custom),
                               (self.mid_button, self.mid), (self.sides_button, self.sides),
                               (self.host_button, self.host)):
            button.emoji = "☑️" if active else "⬜"
            button.style = discord.ButtonStyle.success if active else discord.ButtonStyle.secondary
        self.maps.disabled = not self.custom
        for option in self.maps.options:
            option.default = option.value in self.selected
        self.spin.disabled = not self.pool

    def embed(self):
        pool = "Custom" if self.custom else "TAF"
        embed = discord.Embed(title="7DR  /  Map spin", colour=GOLD,
            description="Choose a pool, tick the extras you want and check the destination before spinning.")
        embed.add_field(name=f"{pool} pool  ·  {len(self.pool)} maps",
                        value=", ".join(self.pool) or "Tick at least one map below.", inline=False)
        if self.sides or self.host:
            embed.add_field(name="Teams", value=" vs ".join(map(discord.utils.escape_markdown, self.teams)))
        embed.add_field(name="Post spin in", value=f"<#{self.channel_id}>")
        if self.shared:
            if self.owner_id:
                embed.add_field(name="Setting up", value=f"<@{self.owner_id}>", inline=False)
            embed.set_footer(text="Shared panel • Resets after a spin or 10 minutes of inactivity.")
        else:
            embed.set_footer(text="Only you can see this setup. It expires after 10 minutes.")
        return embed

    async def interaction_check(self, interaction):
        if self.started or self.is_finished():
            await interaction.response.send_message("This spin has already started.", ephemeral=True)
            return False
        if self.shared:
            if interaction.channel_id != PANEL_CHANNEL or not self.message or interaction.message.id != self.message.id:
                await interaction.response.send_message("Use the current map spin panel.", ephemeral=True)
                return False
            if self.owner_id is None:
                self.owner_id = interaction.user.id
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "Someone else is setting up this draw. Use /mapspin for your own setup.", ephemeral=True)
            return False
        self.expires = monotonic() + 600
        return True

    async def update(self, interaction):
        self.refresh()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="TAF pool", custom_id="7dr:spin:taf", row=0)
    async def taf(self, interaction, button):
        self.custom = False
        await self.update(interaction)

    @discord.ui.button(label="Custom pool", custom_id="7dr:spin:custom", row=0)
    async def custom_pool(self, interaction, button):
        self.custom = True
        await self.update(interaction)

    @discord.ui.select(custom_id="7dr:spin:maps", placeholder="Tick maps for the custom pool", min_values=0, max_values=len(ALL_MAPS), row=1)
    async def maps(self, interaction, select):
        self.selected = tuple(name for name in ALL_MAPS if name in select.values)
        await self.update(interaction)

    @discord.ui.button(label="Midpoint", custom_id="7dr:spin:mid", row=2)
    async def mid_button(self, interaction, button):
        self.mid = not self.mid
        await self.update(interaction)

    @discord.ui.button(label="Sides", custom_id="7dr:spin:sides", row=2)
    async def sides_button(self, interaction, button):
        self.sides = not self.sides
        await self.update(interaction)

    @discord.ui.button(label="Server host", custom_id="7dr:spin:host", row=2)
    async def host_button(self, interaction, button):
        self.host = not self.host
        await self.update(interaction)

    @discord.ui.select(cls=discord.ui.ChannelSelect, custom_id="7dr:spin:target", placeholder="Change target channel", row=3,
                       channel_types=[discord.ChannelType.text, discord.ChannelType.news,
                                      discord.ChannelType.public_thread, discord.ChannelType.private_thread])
    async def target(self, interaction, select):
        self.channel_id = select.values[0].id
        await self.update(interaction)

    @discord.ui.button(label="Set team names", custom_id="7dr:spin:teams", row=4)
    async def team_names(self, interaction, button):
        await interaction.response.send_modal(TeamNames(self))

    @discord.ui.button(label="Reset", custom_id="7dr:spin:reset", row=4)
    async def reset(self, interaction, button):
        self.clear_setup()
        await self.update(interaction)

    @discord.ui.button(label="Spin", custom_id="7dr:spin:run", emoji="🎲", style=discord.ButtonStyle.primary, row=4)
    async def spin(self, interaction, button):
        if self.started or not self.pool or self.channel_id in self.running:
            return await interaction.response.send_message("Choose maps or wait for the current spin to finish.", ephemeral=True)
        self.started = True
        target_id = self.channel_id
        self.running.add(target_id)
        message = None
        try:
            if self.shared:
                # All progress, errors and result links belong to the spinner, never the panel.
                await interaction.response.defer(ephemeral=True, thinking=True)
            else:
                await interaction.response.defer()
            channel = await destination(interaction, target_id)
            if channel is None:
                reason = "Choose an open channel where you and the bot can post messages, links and attachments."
                if self.shared:
                    return await interaction.edit_original_response(content=reason)
                return await interaction.followup.send(reason, ephemeral=True)
            draw = choose(self.pool, WAR_DIARY_MIDPOINTS, self.teams, mid=self.mid, sides=self.sides, host=self.host)
            await interaction.edit_original_response(content=f"Preparing the spin for {channel.mention}…", embed=None, view=None)
            animation, still, duration = await asyncio.to_thread(render, self.pool, WAR_DIARY_MIDPOINTS, draw)
            result = result_embed(draw, interaction.user.display_name)
            silent = discord.AllowedMentions.none()
            if animation:
                intro = discord.Embed(title="7DR  /  Map spin", colour=GOLD,
                    description=f"{'Custom' if self.custom else 'TAF'} pool  •  {len(self.pool)} maps")
                intro.set_image(url="attachment://spin.gif")
                message = await channel.send(embed=intro, file=discord.File(animation, "spin.gif"), allowed_mentions=silent)
                await asyncio.sleep(duration)
                await message.edit(embed=result, attachments=[discord.File(still, "result.png")], allowed_mentions=silent)
            else:
                message = await channel.send(embed=result, file=discord.File(still, "result.png"), allowed_mentions=silent)
            await interaction.edit_original_response(content=f"[View the draw]({message.jump_url})", embed=None, view=None)
        except (discord.HTTPException, OSError, ValueError, KeyError):
            log.exception("7DR map spin failed in %s", target_id)
            if message is None:
                await interaction.edit_original_response(
                    content="Could not post the spin. Check the target, permissions and map files.",
                    embed=None if self.shared else self.embed(), view=None if self.shared else self)
            else:
                await interaction.followup.send(f"The spin was posted. Check the [original draw]({message.jump_url}).",
                                                ephemeral=True)
        finally:
            self.running.discard(target_id)
            if message is None:
                self.started = False
            elif self.shared:
                self.clear_setup()
                await self.message.edit(embed=self.embed(), view=self)
            else:
                self.stop()


class MapSpin(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.running = set()
        self.panel = SpinPanel(None, DEFAULT_TEAMS, PANEL_CHANNEL, self.running)
        self.sync_lock = asyncio.Lock()

    def cog_unload(self):
        self.expire_setup.cancel()
        self.panel.stop()

    @commands.Cog.listener()
    async def on_ready(self):
        await self.sync_panel()
        if not self.expire_setup.is_running():
            self.expire_setup.start()

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        message = self.panel.message
        if payload.channel_id == PANEL_CHANNEL and message and payload.message_id == message.id:
            await self.sync_panel()

    async def sync_panel(self):
        async with self.sync_lock:
            channel = self.bot.get_channel(PANEL_CHANNEL) or await self.bot.fetch_channel(PANEL_CHANNEL)
            if channel.guild.id != MAIN_GUILD_ID:
                raise ValueError("Map spin panel is outside the 7DR server")
            try:
                message_id = int(json.loads(PANEL_STATE.read_text(encoding="utf-8"))["message_id"])
            except (FileNotFoundError, ValueError, KeyError, TypeError):
                message_id = None
            if message_id:
                try:
                    message = await channel.fetch_message(message_id)
                    if message.author.id == self.bot.user.id:
                        self.panel.message = message
                        await message.edit(embed=self.panel.embed(), view=self.panel)
                        return
                except discord.NotFound:
                    pass
            self.panel.message = await channel.send(embed=self.panel.embed(), view=self.panel)
            atomic_json_dump(PANEL_STATE, {"message_id": self.panel.message.id})

    @tasks.loop(seconds=15)
    async def expire_setup(self):
        panel = self.panel
        if panel.owner_id is not None and not panel.started and monotonic() >= panel.expires:
            panel.clear_setup()
            try:
                await panel.message.edit(embed=panel.embed(), view=panel)
            except discord.HTTPException:
                log.exception("Could not refresh the idle map spin panel")

    @app_commands.command(name="mapspin", description="Set up a private map draw and choose where to post it")
    @app_commands.guilds(discord.Object(id=MAIN_GUILD_ID))
    @app_commands.guild_only()
    @app_commands.describe(opponent="Opposing team for sides and host", team="Your team (defaults to 7DR)")
    async def mapspin(self, interaction: discord.Interaction,
                      opponent: app_commands.Range[str, 1, 24] = "Opponent",
                      team: app_commands.Range[str, 1, 24] = "7DR"):
        teams = tuple(" ".join(name.split()) for name in (team, opponent))
        if not all(teams) or teams[0].casefold() == teams[1].casefold():
            return await interaction.response.send_message("Enter two distinct team names.", ephemeral=True)
        view = SpinPanel(interaction.user.id, teams, interaction.channel_id, self.running)
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(MapSpin(bot))
