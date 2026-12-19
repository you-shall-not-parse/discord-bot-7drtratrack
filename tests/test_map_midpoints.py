import asyncio
import tempfile
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, MagicMock, call, patch
from types import SimpleNamespace
import json

import discord
from cogs import mapvote
from cogs.event_map_requests import EventMapRequests, MidpointView
from hll_API_backend import HLLBackendError
from cogs.frontline_web import FrontlineWeb


def sectors(midpoints=("TOWN CENTER", "TRAIN STATION")):
    return [
        {"sector": f"Sector_{index}", "objectives": [
            {"name": name} for name in (midpoints if index == 3 else ("OTHER",))
        ]}
        for index in range(1, 6)
    ]


def live(map_name="carentan_warfare", midpoints=("TOWN CENTER", "TRAIN STATION")):
    return {"mapRconName": map_name, "sectors": sectors(midpoints)}


class MidpointApprovalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = object.__new__(EventMapRequests)
        self.cog.bot = MagicMock()
        self.cog.bot.get_cog.return_value = None
        self.cog._server_map_locks = {}
        self.request = {"server_name": "server_2", "rcon_name": "carentan_warfare", "midpoint": "TOWN CENTER"}
        self.cog._requests = {"1": self.request}
        self.cog._midpoint_options = AsyncMock(return_value=["TOWN CENTER", "TRAIN STATION"])
        self.backend = MagicMock()
        self.backend.get_connected_player_count = AsyncMock(return_value=0)
        self.backend.get_mapvote_game_state = AsyncMock(return_value={
            "num_allied_players": 1, "num_axis_players": 0,
            "matchTimeRemainingSeconds": 3600,
        })
        self.backend.get_sector_options = AsyncMock(return_value=live())
        self.backend.change_map = AsyncMock(return_value={"success": True})
        self.backend.set_sector_layout = AsyncMock(return_value={"success": True, "appliedObjectives": ["A", "B", "TOWN CENTER", "D", "E"]})
        self.cog._backend = MagicMock(return_value=self.backend)
        self.save = patch("cogs.event_map_requests.atomic_json_dump").start()
        self.addCleanup(patch.stopall)

    def attach_voting(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patch.object(mapvote, "MAPVOTE_STATE_FILE", str(Path(tmp.name) / "vote.json")).start()
        bot = self.cog.bot
        bot.get_cog.side_effect = lambda name: self.cog if name == "EventMapRequests" else voting
        voting = mapvote.MapVote(bot)
        voting.ensure_embed = AsyncMock()
        voting._schedule_broadcast_start = AsyncMock()
        voting._fast_forward_match_log_cursor = AsyncMock()
        voting._last_gamestate = self.game("foy_warfare")
        voting.state.reset_for_match(voting._last_gamestate)
        voting.state.record_vote(42, "hill400_warfare")
        voting.state.vote_channel = MagicMock()
        self.rotation = patch.object(mapvote, "rcon_set_rotation", new_callable=AsyncMock).start()
        return voting

    @staticmethod
    def game(layer):
        return {"current_map_id": layer, "current_map_pretty": layer,
                "time_remaining": 3600, "axis_players": 4, "allied_players": 2}

    async def test_map_approval_cancels_then_reopens_only_on_requested_layer(self):
        voting = self.attach_voting()
        old = voting.state
        tasks = [asyncio.create_task(asyncio.sleep(60)) for _ in range(2)]
        voting._broadcast_start_task, voting._set_next_map_task = tasks
        self.request.pop("midpoint")

        async def change(target):
            self.assertFalse(old.active)
            self.assertFalse(voting.state.active)
            self.assertIn("cancelled", voting.build_embed("REQUEST", None).description)
            await voting.tick_task.coro(voting)
            return {"success": True}

        self.backend.change_map.side_effect = change
        await self.cog._apply_map_request(self.request)
        await asyncio.gather(*tasks, return_exceptions=True)
        self.assertTrue(all(task.cancelled() for task in tasks))
        await voting.end_vote_and_queue(self.game("foy_warfare"))
        self.rotation.assert_not_awaited()
        voting._get_latest_match_start_id = AsyncMock(return_value=None)
        voting.get_cached_gamestate = AsyncMock(side_effect=[
            self.game("foy_warfare"), self.game("carentan_warfare"),
        ])
        await voting.tick_task.coro(voting)
        self.assertFalse(voting.state.active)
        await voting.tick_task.coro(voting)
        self.assertTrue(voting.state.active)
        self.assertEqual(voting.state.user_votes, {})
        self.assertNotIn("carentan_warfare", voting.state.options.values())
        self.rotation.assert_not_awaited()

    async def test_midpoint_waits_for_final_restart_even_after_bot_restart(self):
        voting = self.attach_voting()
        self.backend.get_sector_options.side_effect = [live("foy_warfare"), live()]

        async def during_load(seconds):
            await voting.tick_task.coro(voting)
            self.assertFalse(voting.state.active)

        with patch("cogs.event_map_requests.asyncio.sleep", side_effect=during_load):
            await self.cog._apply_map_request(self.request)
        self.backend.change_map.assert_awaited_once()
        self.backend.set_sector_layout.assert_awaited_once()
        restored = mapvote.MapVote(self.cog.bot)
        restored.get_cached_gamestate = AsyncMock(return_value=self.game("carentan_warfare"))
        restored.ensure_embed = AsyncMock()
        restored._schedule_broadcast_start = AsyncMock()
        restored._fast_forward_match_log_cursor = AsyncMock()
        stamp = restored._requested_map["command_ms"]
        restored._get_latest_match_start_id = AsyncMock(side_effect=[stamp - 90000, stamp + 1000])
        await restored.tick_task.coro(restored)
        self.assertFalse(restored.state.active)
        await restored.tick_task.coro(restored)
        self.assertTrue(restored.state.active)
        self.rotation.assert_not_awaited()

    async def test_deferred_request_holds_and_preserves_staff_disable(self):
        voting = self.attach_voting()
        voting.mapvote_enabled = False
        self.backend.get_mapvote_game_state.return_value = {"num_allied_players": 0, "num_axis_players": 0}
        result = await self.cog._apply_map_request(self.request)
        self.assertTrue(result["deferred"])
        self.request["status"] = "waiting_for_players"
        restored = mapvote.MapVote(self.cog.bot)
        self.assertEqual(restored._requested_map["target"], self.request["rcon_name"])
        self.assertFalse(restored.mapvote_enabled)
        await restored.tick_task.coro(restored)
        self.assertFalse(restored.state.active)
        self.rotation.assert_not_awaited()

    async def test_invalid_midpoint_leaves_ballot_alone(self):
        voting = self.attach_voting()
        self.request["midpoint"] = "invalid"
        with self.assertRaises(HLLBackendError):
            await self.cog._apply_map_request(self.request)
        self.assertTrue(voting.state.active)
        self.assertEqual(voting.state.winner(), "hill400_warfare")

    async def test_rejected_change_does_not_keep_voting_paused(self):
        voting = self.attach_voting()
        self.request.pop("midpoint")
        self.backend.change_map.side_effect = HLLBackendError("denied")
        with self.assertRaises(HLLBackendError):
            await self.cog._apply_map_request(self.request)
        voting.get_cached_gamestate = AsyncMock(return_value=self.game("foy_warfare"))
        await voting.tick_task.coro(voting)
        self.assertTrue(voting.state.active)
        self.rotation.assert_not_awaited()

    async def test_approval_during_match_end_lookup_prevents_winner_write(self):
        voting = self.attach_voting()
        voting.bot.get_channel.return_value = None
        lookup = asyncio.Event()
        release = asyncio.Event()

        async def fetch_channel(channel_id):
            lookup.set()
            await release.wait()
            return None

        voting.bot.fetch_channel = fetch_channel

        async def finish():
            async with voting._vote_lock:
                await voting.end_vote_and_queue(self.game("foy_warfare"))

        finishing = asyncio.create_task(finish())
        await lookup.wait()
        self.request.pop("midpoint")
        approval = asyncio.create_task(self.cog._apply_map_request(self.request))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(finishing, approval)
        self.backend.change_map.assert_awaited_once_with("carentan_warfare")
        self.rotation.assert_not_awaited()

    async def test_denial_and_admin_cam_approval_leave_ballot_active(self):
        voting = self.attach_voting()
        self.cog._request_lock = asyncio.Lock()
        self.cog._can_approve = MagicMock(return_value=True)
        self.cog._request_embed = MagicMock()
        self.cog._refresh_panel_embed = AsyncMock()
        self.cog._grant_admin_cam_request = AsyncMock(return_value={"expires_at": 12345})
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=456), message=SimpleNamespace(id=1, edit=AsyncMock()),
            response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()),
        )
        self.request["status"] = "pending"
        await self.cog.resolve_request(interaction, approved=False)
        self.assertEqual(self.request["status"], "denied")
        self.request.update(status="pending", request_type="admin_cam")
        await self.cog.resolve_request(interaction, approved=True)
        self.assertEqual(self.request["status"], "approved")
        self.assertTrue(voting.state.active)
        self.assertEqual(voting.state.winner(), "hill400_warfare")
        self.rotation.assert_not_awaited()

    async def test_same_exact_map_sets_layout_without_map_flip_or_delay(self):
        with patch("cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock) as sleep:
            result = await self.cog._apply_map_request(self.request)
        self.backend.change_map.assert_not_awaited()
        sleep.assert_not_awaited()
        self.backend.set_sector_layout.assert_awaited_once_with(
            "carentan_warfare", ["RANDOM", "RANDOM", "TOWN CENTER", "RANDOM", "RANDOM"]
        )
        self.assertEqual(result["appliedObjectives"][2], "TOWN CENTER")

    async def test_empty_server_defers_without_layout_or_delay(self):
        self.backend.get_mapvote_game_state.return_value = {
            "num_allied_players": 0, "num_axis_players": 0,
            "matchTimeRemainingSeconds": 3600,
        }
        with patch("cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock) as sleep:
            first = await self.cog._apply_map_request(self.request)
            second = await self.cog._apply_map_request(self.request)
        self.assertTrue(first["deferred"])
        self.assertTrue(second["deferred"])
        self.assertIn("Queued", first["message"])
        self.backend.change_map.assert_not_awaited()
        self.backend.get_sector_options.assert_not_awaited()
        self.backend.set_sector_layout.assert_not_awaited()
        sleep.assert_not_awaited()
        self.assertNotIn("map_queued_empty", self.request)

    async def test_player_join_never_reloads_current_map_for_legacy_queue(self):
        self.request["map_queued_empty"] = True
        with patch("cogs.event_map_requests.time.time", return_value=100), patch(
            "cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock
        ) as sleep:
            result = await self.cog._apply_map_request(self.request)
        self.backend.change_map.assert_not_awaited()
        sleep.assert_not_awaited()
        self.assertNotIn("map_queued_empty", self.request)
        self.assertEqual(result["appliedObjectives"][2], "TOWN CENTER")

    async def test_last_player_leaves_during_flip_requeues_without_layout(self):
        self.backend.get_sector_options.side_effect = [live("foy_warfare"), live()]
        self.backend.get_mapvote_game_state.side_effect = [
            {"num_allied_players": 1, "num_axis_players": 0},
            {"num_allied_players": 0, "num_axis_players": 0},
        ]
        with patch("cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock):
            result = await self.cog._apply_map_request(self.request)
        self.assertTrue(result["deferred"])
        self.backend.set_sector_layout.assert_not_awaited()

    async def test_crcon_empty_during_load_resumes_with_layout_only(self):
        self.backend.provider = "crcon"
        online = {"num_allied_players": 1, "num_axis_players": 0}
        empty = {"num_allied_players": 0, "num_axis_players": 0}
        self.backend.get_mapvote_game_state.side_effect = [online, empty, online, online]
        self.backend.get_sector_options.side_effect = [live("foy_warfare"), live(), live(), live()]
        with patch("cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock):
            first = await self.cog._apply_map_request(self.request)
            self.assertTrue(first["deferred"])
            await self.cog._apply_map_request(self.request)
        self.backend.change_map.assert_awaited_once_with("carentan_warfare")
        self.backend.set_sector_layout.assert_awaited_once_with(
            "carentan_warfare", ["RANDOM", "RANDOM", "TOWN CENTER", "RANDOM", "RANDOM"]
        )

    async def test_unknown_population_never_sends_map_or_layout(self):
        self.backend.get_mapvote_game_state.return_value = {}
        self.backend.get_connected_player_count.side_effect = HLLBackendError("offline")
        result = await self.cog._apply_map_request(self.request)
        self.assertTrue(result["deferred"])
        self.backend.change_map.assert_not_awaited()
        self.backend.set_sector_layout.assert_not_awaited()

    async def test_deferred_completion_updates_staff_and_notifies_requester(self):
        self.request.update({
            "status": "waiting_for_players", "map_queued_empty": True,
            "approval_channel_id": 10, "approval_message_id": 20,
            "requester_id": 123, "resolved_by": 456, "friendly_name": "Carentan",
            "created_at": "2026-10-11T12:00:00+00:00",
        })
        message = SimpleNamespace(edit=AsyncMock())
        channel = SimpleNamespace(fetch_message=AsyncMock(return_value=message))
        self.cog._get_channel = AsyncMock(return_value=channel)
        self.cog._notify_map_requester = AsyncMock()
        self.cog._refresh_panel_embed = AsyncMock()
        with patch("cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock):
            await self.cog._resume_deferred_map(self.request)
        self.assertEqual(self.request["status"], "approved")
        self.assertIsNone(message.edit.call_args.kwargs["view"])
        self.assertIn("have now been applied", self.cog._notify_map_requester.call_args.args[1])

    async def test_waiting_request_blocks_another_map_change_on_same_server(self):
        self.request["status"] = "waiting_for_players"
        with self.assertRaisesRegex(HLLBackendError, "waiting for players"):
            await self.cog._apply_map_request({"server_name": "server_2", "rcon_name": "foy_warfare"})
        self.backend.change_map.assert_not_awaited()

    async def test_empty_server_approval_is_saved_as_waiting_and_notifies_requester(self):
        self.request.update({
            "status": "pending", "requester_id": 123, "friendly_name": "Carentan",
            "created_at": "2026-10-11T12:00:00+00:00",
        })
        self.backend.get_mapvote_game_state.return_value = {
            "num_allied_players": 0, "num_axis_players": 0,
        }
        self.cog._request_lock = asyncio.Lock()
        self.cog._can_approve = MagicMock(return_value=True)
        self.cog._notify_map_requester = AsyncMock()
        self.cog._refresh_panel_embed = AsyncMock()
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=456), message=SimpleNamespace(id=1, edit=AsyncMock()),
            response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()),
        )
        await self.cog.resolve_request(interaction, approved=True)
        self.assertEqual(self.request["status"], "waiting_for_players")
        self.assertEqual(self.request["resolved_by"], 456)
        self.assertIn("Midpoint Waiting for Players", interaction.message.edit.call_args.kwargs["embed"].title)
        self.assertIn("waiting for a player", interaction.followup.send.call_args.args[0])
        self.cog._notify_map_requester.assert_awaited_once_with(self.request, self.request["backend_message"])
        self.backend.set_sector_layout.assert_not_awaited()

    async def test_deferred_failure_returns_to_staff_for_retry(self):
        self.request.update({
            "status": "waiting_for_players", "map_queued_empty": True,
            "approval_channel_id": 10, "approval_message_id": 20,
            "requester_id": 123, "resolved_by": 456, "friendly_name": "Carentan",
            "created_at": "2026-10-11T12:00:00+00:00",
        })
        self.backend.set_sector_layout.side_effect = HLLBackendError("unavailable")
        message = SimpleNamespace(edit=AsyncMock())
        self.cog._get_channel = AsyncMock(return_value=SimpleNamespace(fetch_message=AsyncMock(return_value=message)))
        self.cog._approval_view = MagicMock()
        self.cog._notify_map_requester = AsyncMock()
        self.cog._refresh_panel_embed = AsyncMock()
        await self.cog._resume_deferred_map(self.request)
        self.assertEqual(self.request["status"], "pending")
        self.assertEqual(self.request["backend_error"], "unavailable")
        self.assertIs(message.edit.call_args.kwargs["view"], self.cog._approval_view)
        self.assertIn("Staff can retry", self.cog._notify_map_requester.call_args.args[1])

    async def test_different_variant_changes_map_waits_90_seconds_checks_then_sets_layout(self):
        self.backend.get_sector_options.side_effect = [live("carentan_warfare_night"), live()]
        order = MagicMock()
        order.attach_mock(self.backend.get_sector_options, "current")
        order.attach_mock(self.backend.change_map, "change")
        order.attach_mock(self.backend.set_sector_layout, "layout")
        with patch("cogs.event_map_requests.time.time", return_value=100), patch(
            "cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock
        ) as sleep:
            order.attach_mock(sleep, "wait")
            await self.cog._apply_map_request(self.request)
        self.assertEqual(order.mock_calls, [
            call.current(), call.change("carentan_warfare"), call.wait(90), call.current(),
            call.layout("carentan_warfare", ["RANDOM", "RANDOM", "TOWN CENTER", "RANDOM", "RANDOM"]),
        ])
        self.assertEqual(self.request["layout_not_before"], 190)
        self.save.assert_called_once()

    async def test_map_not_loaded_after_delay_does_not_apply_layout(self):
        self.backend.get_sector_options.return_value = live("foy_warfare")
        with patch("cogs.event_map_requests.time.time", return_value=100), patch(
            "cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock
        ):
            with self.assertRaisesRegex(HLLBackendError, "not running yet"):
                await self.cog._apply_map_request(self.request)
        self.backend.set_sector_layout.assert_not_awaited()

    async def test_slow_map_load_rechecks_automatically_without_another_flip(self):
        self.backend.get_sector_options.side_effect = [live("foy_warfare"), live("foy_warfare"), live()]
        with patch("cogs.event_map_requests.time.time", return_value=100), patch(
            "cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock
        ) as sleep:
            await self.cog._apply_map_request(self.request)
        self.backend.change_map.assert_awaited_once_with("carentan_warfare")
        self.assertEqual(sleep.await_args_list, [call(90), call(30)])
        self.backend.set_sector_layout.assert_awaited_once()
        self.assertEqual(self.request["running_map"], "carentan_warfare")
        self.assertEqual(self.request["player_count"], 1)

    async def test_player_leaves_during_load_rechecks_never_applies_midpoint(self):
        self.backend.get_sector_options.return_value = live("foy_warfare")
        self.backend.get_mapvote_game_state.side_effect = [
            {"num_allied_players": 1, "num_axis_players": 0},
            {"num_allied_players": 1, "num_axis_players": 0},
            {"num_allied_players": 0, "num_axis_players": 0},
        ]
        with patch("cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock):
            result = await self.cog._apply_map_request(self.request)
        self.assertTrue(result["deferred"])
        self.backend.set_sector_layout.assert_not_awaited()
        self.assertEqual(self.request["player_count"], 0)

    async def test_failed_first_flip_never_sleeps_or_applies_layout(self):
        self.backend.get_sector_options.return_value = live("foy_warfare")
        self.backend.change_map.side_effect = HLLBackendError("unavailable")
        with patch("cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock) as sleep:
            with self.assertRaises(HLLBackendError):
                await self.cog._apply_map_request(self.request)
        sleep.assert_not_awaited()
        self.backend.set_sector_layout.assert_not_awaited()

    async def test_retry_waits_remaining_delay_without_another_map_flip(self):
        self.request["layout_not_before"] = 190
        with patch("cogs.event_map_requests.time.time", return_value=110), patch(
            "cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock
        ) as sleep:
            await self.cog._apply_map_request(self.request)
        sleep.assert_awaited_once_with(80)
        self.backend.change_map.assert_not_awaited()

    async def test_variant_union_option_is_rejected_if_not_available_on_running_variant(self):
        self.backend.get_sector_options.return_value = live(midpoints=("TRAIN STATION",))
        with self.assertRaisesRegex(HLLBackendError, "running map variant"):
            await self.cog._apply_map_request(self.request)
        self.backend.set_sector_layout.assert_not_awaited()

    async def test_invalid_midpoint_is_rejected_before_server_commands(self):
        self.request["midpoint"] = "FORGED OBJECTIVE"
        with self.assertRaises(HLLBackendError):
            await self.cog._apply_map_request(self.request)
        self.backend.get_sector_options.assert_not_awaited()
        self.backend.change_map.assert_not_awaited()

    async def test_plain_request_changes_once_and_retired_server_is_rejected(self):
        await self.cog._apply_map_request({"server_name": "server_2", "rcon_name": "map"})
        with self.assertRaises(HLLBackendError):
            await self.cog._apply_map_request({"server_name": "hllv", "rcon_name": "map"})
        self.backend.change_map.assert_awaited_once_with("map")
        self.backend.get_sector_options.assert_not_awaited()
        self.backend.set_sector_layout.assert_not_awaited()

    async def test_other_approval_cannot_change_map_during_wait(self):
        self.backend.get_sector_options.side_effect = [live("foy_warfare"), live()]
        waiting = asyncio.Event()
        release = asyncio.Event()

        async def delay(_seconds):
            waiting.set()
            await release.wait()

        with patch("cogs.event_map_requests.time.time", return_value=100), patch(
            "cogs.event_map_requests.asyncio.sleep", side_effect=delay
        ):
            first = asyncio.create_task(self.cog._apply_map_request(self.request))
            await waiting.wait()
            second = asyncio.create_task(self.cog._apply_map_request({"server_name": "server_2", "rcon_name": "foy_warfare"}))
            release.set()
            await asyncio.gather(first, second)
        self.assertEqual(self.backend.method_calls[-2:], [
            call.set_sector_layout("carentan_warfare", ["RANDOM", "RANDOM", "TOWN CENTER", "RANDOM", "RANDOM"]),
            call.change_map("foy_warfare"),
        ])

    async def test_discord_picker_sends_selected_midpoint(self):
        self.cog.create_request = AsyncMock()
        picker = MidpointView(self.cog, self.request, ["TOWN CENTER", "TRAIN STATION"]).children[0]
        picker._values = ["1"]
        interaction = MagicMock()
        interaction.response.defer = AsyncMock()
        await picker.callback(interaction)
        self.cog.create_request.assert_awaited_once_with(interaction, {**self.request, "midpoint": "TRAIN STATION"})

    async def test_map_picker_opens_before_a_midpoint_has_been_selected(self):
        self.cog._map_catalogue = AsyncMock(return_value=[{"rcon_name": "carentan_warfare", "friendly_name": "Carentan"}])
        interaction = MagicMock()
        interaction.followup.send = AsyncMock()
        await self.cog.open_map_picker(interaction, server_name="server_2", server_label="Public")
        interaction.followup.send.assert_awaited_once()

    async def test_submission_preserves_midpoint_and_staff_embed_shows_it(self):
        self.cog._requests = {}
        self.cog._request_lock = asyncio.Lock()
        self.cog._approval_view = None
        channel = SimpleNamespace(id=10, send=AsyncMock(return_value=SimpleNamespace(id=20)))
        self.cog._get_channel = AsyncMock(return_value=channel)
        interaction = SimpleNamespace(user=SimpleNamespace(id=123), channel_id=99, followup=SimpleNamespace(send=AsyncMock()))
        data = {**self.request, "server_label": "Public", "friendly_name": "Carentan"}
        await self.cog.create_request(interaction, data)
        self.assertEqual(self.cog._requests["20"]["midpoint"], "TOWN CENTER")
        embed = channel.send.call_args.kwargs["embed"]
        fields = {field.name: field.value for field in embed.fields}
        self.assertIn("TOWN CENTER", fields.values())
        self.assertEqual(fields["Running map (last checked)"], "carentan_warfare")
        self.assertEqual(fields["Players online (last checked)"], "1")
        self.assertIn("Server checked", fields)

    async def test_empty_or_unknown_midpoint_reaches_staff(self):
        self.cog._request_lock = asyncio.Lock()
        self.cog._approval_view = None
        channel = SimpleNamespace(id=10, send=AsyncMock(return_value=SimpleNamespace(id=20)))
        self.cog._get_channel = AsyncMock(return_value=channel)
        interaction = SimpleNamespace(user=SimpleNamespace(id=123), channel_id=99, followup=SimpleNamespace(send=AsyncMock()))
        for state in ({"num_allied_players": 0, "num_axis_players": 0}, {}):
            with self.subTest(state=state):
                self.cog._requests = {}
                self.backend.get_mapvote_game_state.return_value = state
                if not state:
                    self.backend.get_connected_player_count.side_effect = HLLBackendError("unavailable")
                await self.cog.create_request(interaction, {**self.request, "server_label": "Public", "friendly_name": "Carentan"})
                self.assertEqual(self.cog._requests["20"]["status"], "pending")
                self.backend.change_map.assert_not_awaited()
                self.backend.set_sector_layout.assert_not_awaited()

    async def test_zero_team_counts_with_live_player_and_stale_objectives(self):
        self.backend.get_mapvote_game_state.return_value = {"num_allied_players": 0, "num_axis_players": 0}
        self.backend.get_connected_player_count.return_value = 1
        self.backend.get_sector_options.side_effect = [live(midpoints=("OTHER",)), live(midpoints=("Town-Center",))]
        with patch("cogs.event_map_requests.asyncio.sleep", new_callable=AsyncMock):
            await self.cog._apply_map_request(self.request)
        self.assertEqual(self.request["player_count"], 1)
        self.backend.set_sector_layout.assert_awaited_once_with(
            "carentan_warfare", ["RANDOM", "RANDOM", "Town-Center", "RANDOM", "RANDOM"]
        )

    async def test_deleted_approval_replaced_and_rekeyed_on_failure(self):
        self.request.update(status="waiting_for_players", approval_message_id=1, approval_channel_id=10,
                            requester_id=123, friendly_name="Carentan", created_at="2026-10-11T12:00:00+00:00")
        self.cog._request_lock = asyncio.Lock()
        self.cog._approval_view = MagicMock()
        self.cog._notify_map_requester = AsyncMock()
        self.cog._refresh_panel_embed = AsyncMock()
        self.backend.set_sector_layout.side_effect = HLLBackendError("unavailable")
        missing = discord.NotFound(MagicMock(status=404), {"code": 10008, "message": "Unknown Message"})
        channel = SimpleNamespace(fetch_message=AsyncMock(side_effect=missing), send=AsyncMock(return_value=SimpleNamespace(id=32)))
        self.cog._get_channel = AsyncMock(return_value=channel)
        await self.cog._resume_deferred_map(self.request)
        self.assertEqual(list(self.cog._requests), ["32"])
        self.assertEqual(self.request["status"], "pending")
        self.assertIs(channel.send.call_args.kwargs["view"], self.cog._approval_view)

    async def test_normal_map_request_on_empty_server_reaches_staff_with_zero_players(self):
        self.backend.get_mapvote_game_state.return_value = {
            "num_allied_players": 0, "num_axis_players": 0,
        }
        self.cog._requests = {}
        self.cog._request_lock = asyncio.Lock()
        self.cog._approval_view = None
        channel = SimpleNamespace(id=10, send=AsyncMock(return_value=SimpleNamespace(id=20)))
        self.cog._get_channel = AsyncMock(return_value=channel)
        interaction = SimpleNamespace(user=SimpleNamespace(id=123), channel_id=99, followup=SimpleNamespace(send=AsyncMock()))
        await self.cog.create_request(interaction, {
            **self.request, "midpoint": "", "server_label": "Public", "friendly_name": "Carentan",
        })
        fields = {field.name: field.value for field in channel.send.call_args.kwargs["embed"].fields}
        self.assertEqual(fields["Players online (last checked)"], "0")
        self.assertEqual(self.cog._requests["20"]["status"], "pending")

    async def test_forged_submission_never_reaches_staff(self):
        self.cog._get_channel = AsyncMock()
        interaction = SimpleNamespace(followup=SimpleNamespace(send=AsyncMock()))
        await self.cog.create_request(interaction, {**self.request, "server_label": "Public", "midpoint": "FORGED"})
        self.cog._get_channel.assert_not_awaited()
        interaction.followup.send.assert_awaited_once()

    async def test_catalogue_matches_exact_variant_and_is_cached(self):
        self.cog._midpoint_options = EventMapRequests._midpoint_options.__get__(self.cog)
        self.cog._sector_lock = asyncio.Lock()
        self.backend.get_all_sector_options = AsyncMock(return_value=[{
            "variants": ["carentan_warfare", "carentan_warfare_night"], "sectors": sectors(),
        }])
        with patch("cogs.event_map_requests._read_json", return_value={}):
            self.assertEqual(await self.cog._midpoint_options(self.request), ["TOWN CENTER", "TRAIN STATION"])
        cached = {"fetched_at": 100, "maps": self.backend.get_all_sector_options.return_value}
        with patch("cogs.event_map_requests._read_json", return_value=cached), patch("cogs.event_map_requests.time.time", return_value=110):
            self.assertEqual(await self.cog._midpoint_options(self.request), ["TOWN CENTER", "TRAIN STATION"])
            self.assertEqual(await self.cog._midpoint_options({**self.request, "rcon_name": "unknown"}), [])
        self.backend.get_all_sector_options.assert_awaited_once()

    async def test_website_submission_passes_midpoint_to_validated_request_flow(self):
        self.cog._map_catalogue = AsyncMock(return_value=[{"rcon_name": "carentan_warfare", "friendly_name": "Carentan"}])
        self.cog.create_request = AsyncMock()
        service = FrontlineWeb(SimpleNamespace(get_cog=lambda _: self.cog))
        member = SimpleNamespace(guild=SimpleNamespace(), id=123)
        service._session_member = MagicMock(return_value=(None, member))
        request = SimpleNamespace(json=AsyncMock(return_value={
            "kind": "map", "server_name": "server_2", "rcon_name": "carentan_warfare", "midpoint": "TOWN CENTER",
        }))
        await service.submit_game_request(request)
        self.assertEqual(self.cog.create_request.call_args.args[1]["midpoint"], "TOWN CENTER")

    async def test_website_options_include_public_midpoints(self):
        self.cog._map_catalogue = AsyncMock(return_value=[{"rcon_name": "carentan_warfare", "friendly_name": "Carentan"}])
        service = FrontlineWeb(SimpleNamespace(get_cog=lambda _: self.cog))
        service._session_member = MagicMock(return_value=(None, SimpleNamespace()))
        response = await service.game_request_options(SimpleNamespace())
        self.assertEqual(json.loads(response.text)["maps"]["server_2"][0]["midpoints"], ["TOWN CENTER", "TRAIN STATION"])
