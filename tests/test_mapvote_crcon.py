import asyncio
from unittest.mock import AsyncMock, Mock

from cogs import mapvote


def test_channel_migration_enables_once(monkeypatch, tmp_path):
    monkeypatch.setattr(mapvote, "MAPVOTE_STATE_FILE", tmp_path / "vote.json")
    mapvote.save_persistent_state({"channel_id": 123, "message_id": 456, "mapvote_enabled": False})
    cog = mapvote.MapVote(Mock())
    assert cog.saved_channel_id == 1583904480204693595
    assert cog.mapvote_enabled and cog.saved_message_id is None
    cog.mapvote_enabled = False
    cog._save_state_file()
    assert not mapvote.MapVote(Mock()).mapvote_enabled


def test_new_match_refreshes_menu_and_excludes_current_layer(monkeypatch, tmp_path):
    monkeypatch.setattr(mapvote, "MAPVOTE_STATE_FILE", tmp_path / "vote.json")

    async def run():
        cog = mapvote.MapVote(Mock())
        cog.ensure_embed = AsyncMock()
        cog._schedule_broadcast_start = AsyncMock()
        state = {"current_map_id": "foy_warfare", "current_map_pretty": "Foy", "time_remaining": 3600}
        await cog.start_vote(state)
        assert "foy_warfare" not in cog.state.options.values()
        old = cog.vote_view = mapvote.MapVoteView(cog.state, cog)
        await cog.start_vote(dict(state, current_map_id="carentan_warfare"))
        assert old.is_finished() and cog.vote_view is None
        assert "carentan_warfare" not in cog.state.options.values()
        assert "foy_warfare" in cog.state.options.values()

    asyncio.run(run())
