"""Private setup and public map draws for the 7DR Discord server."""
from __future__ import annotations

import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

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


class SpinPanel(discord.ui.View):
    def __init__(self, owner_id, teams, channel_id, running):
        super().__init__(timeout=600)
        self.owner_id = owner_id
        self.teams = teams
        self.channel_id = channel_id
        self.running = running
        self.custom = False
        self.selected = ()
        self.mid = self.sides = self.host = True
        self.started = False
        self.maps.options = [discord.SelectOption(label=name, value=name) for name in ALL_MAPS]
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
        embed.set_footer(text="Only you can see this setup. It expires after 10 minutes.")
        return embed

    async def interaction_check(self, interaction):
        if interaction.user.id == self.owner_id and not self.started:
            return True
        await interaction.response.send_message("Open a fresh setup with /mapspin.", ephemeral=True)
        return False

    async def update(self, interaction):
        self.refresh()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="TAF pool", row=0)
    async def taf(self, interaction, button):
        self.custom = False
        await self.update(interaction)

    @discord.ui.button(label="Custom pool", row=0)
    async def custom_pool(self, interaction, button):
        self.custom = True
        await self.update(interaction)

    @discord.ui.select(placeholder="Tick maps for the custom pool", min_values=0, max_values=len(ALL_MAPS), row=1)
    async def maps(self, interaction, select):
        self.selected = tuple(name for name in ALL_MAPS if name in select.values)
        await self.update(interaction)

    @discord.ui.button(label="Midpoint", row=2)
    async def mid_button(self, interaction, button):
        self.mid = not self.mid
        await self.update(interaction)

    @discord.ui.button(label="Sides", row=2)
    async def sides_button(self, interaction, button):
        self.sides = not self.sides
        await self.update(interaction)

    @discord.ui.button(label="Server host", row=2)
    async def host_button(self, interaction, button):
        self.host = not self.host
        await self.update(interaction)

    @discord.ui.select(cls=discord.ui.ChannelSelect, placeholder="Change target channel", row=3,
                       channel_types=[discord.ChannelType.text, discord.ChannelType.news,
                                      discord.ChannelType.public_thread, discord.ChannelType.private_thread])
    async def target(self, interaction, select):
        self.channel_id = select.values[0].id
        await self.update(interaction)

    @discord.ui.button(label="Spin", emoji="🎲", style=discord.ButtonStyle.primary, row=4)
    async def spin(self, interaction, button):
        if self.started or not self.pool or self.channel_id in self.running:
            return await interaction.response.send_message("Choose maps or wait for the current spin to finish.", ephemeral=True)
        self.started = True
        target_id = self.channel_id
        self.running.add(target_id)
        message = None
        try:
            await interaction.response.defer()
            channel = await destination(interaction, target_id)
            if channel is None:
                return await interaction.followup.send(
                    "Choose an open channel where you and the bot can post messages, links and attachments.", ephemeral=True)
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
                    embed=self.embed(), view=self)
            else:
                await interaction.followup.send(f"The spin was posted. Check the [original draw]({message.jump_url}).",
                                                ephemeral=True)
        finally:
            self.running.discard(target_id)
            if message is None:
                self.started = False
            else:
                self.stop()


class MapSpin(commands.Cog):
    def __init__(self):
        self.running = set()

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
    await bot.add_cog(MapSpin())
