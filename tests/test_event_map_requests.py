import sys
import types
import unittest
import runpy
from unittest.mock import AsyncMock, MagicMock, call, patch

try:
    import requests  # noqa: F401
except ModuleNotFoundError:
    requests_stub = types.ModuleType("requests")
    requests_stub.Response = object
    requests_stub.RequestException = RuntimeError
    requests_stub.request = MagicMock()
    requests_stub.post = MagicMock()
    requests_stub.get = MagicMock()
    sys.modules["requests"] = requests_stub

from cogs.event_map_requests import (
    ADMIN_CAM_SERVER_OPTIONS,
    MAP_SERVER_OPTIONS,
    EventMapRequests,
)
from cogs.t17serveradmin import ADMIN_CAM_SERVER_CHOICES, T17ServerAdmin


class EventMapRequestConfigurationTests(unittest.TestCase):
    def test_only_public_can_be_selected(self):
        self.assertEqual(MAP_SERVER_OPTIONS, {"server_2": "Public"})
        self.assertEqual(ADMIN_CAM_SERVER_OPTIONS, MAP_SERVER_OPTIONS)
        self.assertEqual(
            [(choice.name, choice.value) for choice in ADMIN_CAM_SERVER_CHOICES],
            [("Public", "server_2")],
        )

    def test_public_is_the_only_crcon_target(self):
        config = runpy.run_path("config/hll_API_config.py")
        self.assertEqual(set(config["HLL_BACKEND_SERVERS"]), {"server_2"})
        self.assertEqual(config["get_hll_backend_status"]()["provider"], "crcon")
        with self.assertRaises(KeyError):
            config["get_hll_backend_status"]("hllv")

class T17ServerAdminIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_retires_events_requests_and_preserves_live_requests(self):
        requests = {
            "events": {"server_name": "events", "status": "pending"},
            "main": {"server_name": "main", "status": "processing"},
            "legacy": {"status": "pending"},
            "public": {"server_name": "server_2", "status": "pending"},
            "hllv": {"server_name": "hllv", "status": "pending"},
            "queued": {"server_name": "server_2", "status": "waiting_for_players", "map_queued_empty": True},
            "history": {"server_name": "events", "status": "approved"},
        }
        bot = MagicMock()
        bot.loop.create_task.side_effect = lambda coroutine: coroutine.close()
        with patch("cogs.event_map_requests._read_json", side_effect=[{}, requests]), patch(
            "cogs.event_map_requests.atomic_json_dump"
        ) as save:
            EventMapRequests(bot)
        for key in ("events", "main", "legacy", "hllv"):
            self.assertEqual(requests[key]["status"], "cancelled")
        for key in ("public",):
            self.assertEqual(requests[key]["status"], "pending")
        self.assertEqual(requests["history"]["status"], "approved")
        self.assertEqual(requests["queued"]["status"], "waiting_for_players")
        self.assertTrue(requests["queued"]["map_queued_empty"])
        save.assert_called_once()

    async def test_startup_preserves_only_public_removal_timers(self):
        cog = object.__new__(T17ServerAdmin)
        cog._load_state = MagicMock(return_value={"grants": {
            "events": {"server_name": "main"},
            "legacy": {},
            "public": {"server_name": "server_2"},
            "hllv": {"server_name": "hllv"},
        }})
        cog._remove_grant_record = MagicMock()
        cog._schedule_removal = MagicMock()
        await cog._restore_pending_grants()
        self.assertEqual(cog._remove_grant_record.call_args_list, [call("events"), call("legacy"), call("hllv")])
        self.assertEqual(cog._schedule_removal.call_args_list, [call("public")])

    async def test_hll_servers_keep_using_t17_resolution(self):
        cog = object.__new__(T17ServerAdmin)
        cog.lookup = MagicMock()
        cog.lookup.resolve_member_for_role = AsyncMock(
            return_value=("t17-123", "stored_mapping", ["Player"])
        )

        member = MagicMock()
        result = await cog.resolve_admin_cam_identity(member, "server_2")

        self.assertEqual(result, ("t17-123", "stored_mapping", ["Player"], "T17 ID"))
        cog.lookup.resolve_member_for_role.assert_awaited_once_with(
            member,
            role_name="t17serveradmin",
        )


if __name__ == "__main__":
    unittest.main()
