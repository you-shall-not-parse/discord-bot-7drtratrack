# 7DR bot migration to CRCON v12.4.0

This applies to the 7DR bot on the same Ubuntu host as CRCON. The League bot
has a separate repository and service. Keep the existing provider selected
until the read checks pass. Keep credentials out of Git and Discord.

## Read-only checks

Run `python3 deploy/check_crcon.py` from the checkout with Requests installed.
The checker prompts privately for the 7DRBOT key if absent from the shell
environment. It always targets loopback port 8090. It does not load the
bot's .env or start Discord.

For a server without this checkout, build the standalone checker locally
with `python deploy/check_crcon.py --package 7DR-check-crcon.pyz`. Copy it
to the server and run `python3 7DR-check-crcon.pyz`. It contains the client
and configuration readers, excluding .env and player data. Repeat during
a populated match to check nonempty kill events.

## Behaviour and live checks

| Feature | CRCON behaviour | Check during rollout |
| --- | --- | --- |
| Dashboard and home raids | Admin game state for dashboard, public stats for raids | Compare counts, time and map. Check old webhook feeds for duplicate tiles. |
| Killfeed and challenges | Structured recent logs and set_broadcast | Check kills, team kills, suicides, match boundaries and clearing. Use only one broadcast scheduler. |
| VIP rewards | Read existing VIPs, add or extend to a UTC deadline | Verify expiry with a test player. Permanent and longer VIPs should remain intact. Individual removal is a client method. CRCON handles expiry. |
| Voting | Set full rotation and check the reported next map | CRCON has no separate Bifrost next-map command. Verify with shuffle and competing vote automation off. A mismatch is reported without forcing a map change. |
| Map requests | Catalogue, objective rows, immediate change and layout | Test a supported warfare layer with players online. Verify Sector 3 and four random sectors. |
| Spectator | Check game roles before adding or removing Spectator | Test a temporary grant and expiry. |
| T17 | Local Discord role index continues | External guild sync is off in CRCON mode. CRCON account fields stay unchanged. |
| Historical links | Old 7DR CRCON domains resolve to the new stats host | Existing Bifrost UUID links and third-party raids retain their provider handling. No automatic UUID conversion. |

HLLV has no CRCON server configured. Controls expose only Public in CRCON
mode. Saved HLLV data stays available for rollback. Let pending VIP rewards,
approved map changes and temporary camera grants finish on the old provider
first, especially HLLV grants. Avoid running two copies of the bot.

## Switch and rollback

Back up the private bot .env and data. Deploy the tested code and set
the following in the 7DR bot's .env. Retain Bifrost settings for rollback.

```dotenv
HLL_BACKEND_PROVIDER=crcon
CRCON_PANEL_URL=http://127.0.0.1:8090/api
CRCON_API_KEY=REPLACE_WITH_PRIVATE_KEY
RAID_HOME_STATS_URL=https://7drstats.hllfrontline.com/
```

For a separate VPS use an HTTPS admin API reachable from that host. Never
send admin credentials to the public statistics service.

During a quiet window restart only the 7DR bot on this OCI host.

```bash
sudo systemctl restart traineetrackpyth.service
systemctl is-active traineetrackpyth.service
sudo journalctl -u traineetrackpyth.service --since '5 minutes ago' --no-pager
```

Review logs privately. Test writes one feature at a time. If a check fails,
pause the affected automation, reconcile changes made in game, restore
the previous provider and raid URL, and restart the same service. Switching
providers does not undo game commands. Leave CRCON and the League bot running.
