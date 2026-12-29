import asyncio
from itertools import product
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands
from PIL import Image

from cogs import mapspin as spin
from data_paths import data_path
from mapspin_art import choose, render


def test_catalogue_and_options():
    assert len(spin.TAF_MAPS) == 14
    assert len(spin.ALL_MAPS) == 20
    assert set(spin.ALL_MAPS) - set(spin.TAF_MAPS) == {
        "Stalingrad", "Driel", "Remagen", "Smolensk", "Tobruk", "El Alamein"}
    for name in spin.ALL_MAPS:
        slug = name.lower().replace(" ", "").replace(".", "")
        with Image.open(data_path("taf_maps", slug + "-day.webp", ensure_dir=False)) as image:
            image.verify()
        assert len(spin.WAR_DIARY_MIDPOINTS[name]) == 3
    for mid, sides, host in product((False, True), repeat=3):
        draw = choose(("Driel",), spin.WAR_DIARY_MIDPOINTS, ("7DR", "RMC"), mid=mid, sides=sides, host=host)
        assert draw.name == "Driel"
        assert bool(draw.midpoint) == mid
        if mid:
            assert draw.midpoint in spin.WAR_DIARY_MIDPOINTS["Driel"]
        fields = {f.name: f.value for f in spin.result_embed(draw, "Test").fields}
        assert ("Midpoint" in fields) == mid
        assert ("Server host" in fields) == host
        assert ("Allies" in fields) == ("Axis" in fields) == sides
        if sides:
            assert {fields["Allies"], fields["Axis"]} == {"7DR", "RMC"}


def test_real_spin_and_still():
    for pool, mid, count in [(("Foy",), False, 1), (("Foy", "Driel"), False, 13),
                             (("Foy",), True, 14), (spin.TAF_MAPS, True, 26)]:
        draw = choose(pool, spin.WAR_DIARY_MIDPOINTS, ("7DR", "RMC"), mid=mid, sides=True, host=True)
        gif, png, duration = render(pool, spin.WAR_DIARY_MIDPOINTS, draw)
        with Image.open(png) as still:
            assert still.size == (720, 405)
        if count == 1:
            assert gif is None and duration == 0
        else:
            with Image.open(gif) as animation:
                assert animation.n_frames == count
                total = 0
                for i in range(count):
                    animation.seek(i)
                    total += animation.info["duration"]
                assert total / 1000 == duration


def interaction():
    guild = Mock(id=spin.MAIN_GUILD_ID)
    channel = Mock(spec=discord.TextChannel)
    channel.guild = guild
    channel.mention = "<#42>"
    channel.permissions_for.return_value = discord.Permissions.all()
    channel.send = AsyncMock(return_value=SimpleNamespace(edit=AsyncMock(), jump_url="https://discord.com/test"))
    guild.get_channel_or_thread.return_value = channel
    return SimpleNamespace(user=SimpleNamespace(id=1, display_name="Test"), guild=guild,
                           channel_id=42, response=AsyncMock(), followup=AsyncMock(),
                           edit_original_response=AsyncMock()), channel


def test_command_and_custom_draw():
    async def run():
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        await spin.setup(bot)
        command = bot.tree.get_command("mapspin", guild=discord.Object(id=spin.MAIN_GUILD_ID))
        request, channel = interaction()
        await command.callback(command.binding, request, "RMC", "7DR")
        options = request.response.send_message.call_args.kwargs
        assert options["ephemeral"]
        panel = options["view"]
        assert len(panel.to_components()) == 5
        assert panel.pool == spin.TAF_MAPS and panel.maps.disabled
        await panel.custom_pool.callback(request)
        assert panel.spin.disabled and not panel.maps.disabled
        panel.maps.values.append("Driel")
        await panel.maps.callback(request)
        await panel.taf.callback(request)
        assert "Driel" not in panel.pool
        await panel.custom_pool.callback(request)
        assert panel.pool == ("Driel",) and not panel.spin.disabled
        for btn in (panel.mid_button, panel.sides_button, panel.host_button):
            await btn.callback(request)
        panel.target.values.append(SimpleNamespace(id=123))
        await panel.target.callback(request)
        await panel.spin.callback(request)
        request.guild.get_channel_or_thread.assert_called_once_with(123)
        channel.send.assert_awaited_once()
        posted = channel.send.call_args.kwargs
        assert posted["embed"].title == "Driel" and not posted["embed"].fields
        assert posted["file"].filename == "result.png"
        assert panel.is_finished()
        await bot.close()
    asyncio.run(run())


def test_permissions_and_animated_post():
    async def run():
        request, channel = interaction()
        panel = spin.SpinPanel(1, ("7DR", "RMC"), 42, set())
        channel.permissions_for.return_value.attach_files = False
        await panel.spin.callback(request)
        channel.send.assert_not_awaited()
        assert not panel.started and not panel.running
        channel.permissions_for.return_value.attach_files = True
        with patch.object(asyncio, "sleep", new_callable=AsyncMock):
            await panel.spin.callback(request)
        assert channel.send.call_args.kwargs["file"].filename == "spin.gif"
        final = channel.send.return_value.edit.call_args.kwargs
        assert final["attachments"][0].filename == "result.png"
        assert len(final["embed"].fields) == 4
        assert not panel.running
    asyncio.run(run())
