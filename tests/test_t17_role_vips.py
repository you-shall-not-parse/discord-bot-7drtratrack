import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import clan_t17_lookup
from cogs import t17_role_index as index, t17_role_vips as roles
from hll_API_backend import CRCONBackendClient, HLLBackendError


class Server(CRCONBackendClient):
    def __init__(self):
        super().__init__({})
        self.rows = {}
        self.posts = []
        self.reject = set()

    def vip(self, pid, expiry=None):
        self.rows[pid] = {"player_id": pid, "name": "Existing", "vip_expiration": expiry}

    async def _request(self, method, endpoint, payload=None):
        if method == "GET":
            assert endpoint == "get_vip_ids"
            return 200, {"result": list(self.rows.values())}
        assert method == "POST"
        self.posts.append((endpoint, payload))
        pid = payload["player_id"]
        if pid in self.reject:
            return 200, {"result": False}
        if endpoint == "add_vip":
            self.vip(pid, payload["expiration"])
        else:
            assert endpoint == "remove_vip"
            del self.rows[pid]
        return 200, {"result": True}

    def sync(self, members, current=lambda: True):
        return asyncio.run(roles.sync_role_vips(self, 42, members, current))


@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.setattr(roles, "GRANT_FILE", tmp_path / "grants.json")
    return Server()


def test_grant_upgrade_adopt_and_remove_after_restart(server):
    server.vip("timed", "2099-01-01T00:00:00Z")
    server.vip("permanent", "3000-01-01T00:00:00Z")
    server.vip("manual")
    server.vip("outsider")
    members = {1: ("new", "New"), 2: ("timed", "Timed"), 3: ("permanent", "P"), 4: ("manual", "M")}
    assert all(ok for ok, _ in server.sync(members).values())
    assert server.posts == [
        ("add_vip", {"player_id": pid, "description": name, "expiration": "3000-01-01T00:00:00+00:00"})
        for pid, name in [("new", "New"), ("timed", "Timed")]
    ]
    server.posts.clear()
    server.sync(members)
    assert not server.posts
    restarted = Server()
    restarted.rows = server.rows.copy()
    restarted.sync({})
    assert set(restarted.rows) == {"outsider"}
    assert len(restarted.posts) == 4
    assert json.loads(roles.GRANT_FILE.read_text()) == {}


def test_unresolved_duplicate_or_failed_replacement_does_not_revoke(server):
    server.sync({1: ("old", "Player")})
    server.posts.clear()
    assert not server.sync({1: ("", "Player")})[1][0]
    assert not server.sync({1: ("dup", "Player"), 2: ("DUP", "Other")})[1][0]
    assert not server.posts
    server.reject.add("new")
    assert not server.sync({1: ("new", "Player")})[1][0]
    assert set(server.rows) == {"old"}
    server.reject.clear()
    server.sync({1: ("new", "Player")})
    assert set(server.rows) == {"new"}
    assert [name for name, _ in server.posts[-2:]] == ["add_vip", "remove_vip"]


def test_retry_removal_and_repair_missing_vip(server):
    server.sync({7: ("id", "Name")})
    server.rows.clear()
    server.sync({7: ("id", "Name")})
    assert len(server.posts) == 2
    server.reject.add("id")
    assert not server.sync({})[7][0]
    assert "id" in roles._read_grants()
    server.reject.clear()
    server.sync({})
    assert not server.rows


def test_changed_roster_or_timed_replacement_prevents_stale_removal(server):
    server.vip("id")
    server.sync({1: ("id", "Player")})
    assert not server.sync({}, current=Mock(side_effect=[True, False]))[1][0]
    server.vip("id", "2099-02-01T00:00:00Z")
    server.sync({})
    assert not server.posts


def test_malformed_roster_aborts_without_revoking(server):
    server.vip("id")
    server.sync({1: ("id", "Player")})
    server.vip("ID")
    with pytest.raises(HLLBackendError):
        server.sync({})
    assert not server.posts
    assert "id" in roles._read_grants()


def test_read_only_coverage_report(capsys):
    from deploy.check_7dr import audit_vips
    audit_vips([{"user_id": 7, "t17_id": "A"}, {"user_id": 8}],
               {"a": {"vip_expiration": "3000-01-01T00:00:00Z"}}, {"a": {"member_id": 7}})
    report = capsys.readouterr().out
    assert "Permanent and managed: 1" in report
    assert "Unresolved T17: 1" in report


def test_sync_issues_are_logged_and_only_role_changes_are_posted():
    channel = Mock(send=AsyncMock())
    bot = Mock(get_channel=Mock(return_value=channel))
    cog = index.T17RoleIndex(bot)
    cog.logger = Mock()
    issues = "Basic Trained VIP sync needs attention"

    async def run():
        await cog._post_role_change_results({}, {}, issues)
        await cog._post_role_change_results({}, {}, issues)
        bot.get_channel.assert_not_called()
        cog.logger.warning.assert_called_once_with("%s", issues)
        await cog._post_role_change_results(
            {7: {"action": "added", "display_name": "Player"}},
            {7: (True, "VIP granted")}, issues + " again",
        )
        channel.send.assert_awaited_once()
        assert "VIP granted" in channel.send.await_args.args[0]
        assert issues not in channel.send.await_args.args[0]

    asyncio.run(run())


def test_live_role_lookup_override_and_departure(server, tmp_path, monkeypatch):
    monkeypatch.setattr(clan_t17_lookup, "CLAN_T17_MAP_FILE", str(tmp_path / "mapping.json"))
    monkeypatch.setattr(index, "STATE_FILE", str(tmp_path / "index.json"))
    role = SimpleNamespace(id=42, name="Basic Trained", members=[])
    guild = SimpleNamespace(id=index.GUILD_ID, roles=[role], chunked=True, unavailable=False)
    member = SimpleNamespace(id=7, guild=guild, display_name="Player#123", name="Player",
                             global_name=None, roles=[role])
    role.members.append(member)
    bot = Mock(wait_until_ready=AsyncMock(), is_ready=Mock(return_value=True),
               get_guild=Mock(return_value=guild))
    cog = index.T17RoleIndex(bot)
    cog.lookup._backend = server
    cog._publish_index_html = AsyncMock(return_value=SimpleNamespace(id=123))
    cog._post_role_change_results = AsyncMock()
    cog._schedule_sync = Mock()

    async def run():
        cog.lookup.set_manual_override(guild.id, 7, "first", updated_by=9)
        await cog._sync_index(reason="ready")
        assert set(server.rows) == {"first"}
        cog.lookup.set_manual_override(guild.id, 7, "second", updated_by=9)
        await cog.refresh_member_override(member)
        assert set(server.rows) == {"second"}
        role.members.clear()
        guild.chunked = False
        guild.chunk = AsyncMock()
        with pytest.raises(RuntimeError, match="incomplete"):
            await cog._sync_index(reason="periodic")
        assert set(server.rows) == {"second"}
        guild.chunked = True
        await cog.on_member_remove(member)
        cog._schedule_sync.assert_called_once_with(reason="member_remove")
        await cog._sync_index(reason="member_remove")
        assert not server.rows

    asyncio.run(run())
