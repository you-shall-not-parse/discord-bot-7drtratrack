# Moving from Bifrost to CRCON

7th Armoured Division (7DR)  |  18–20 December 2026

Following Bifrost’s decision to discontinue support for Hell Let Loose, we moved administration, statistics and Discord integrations to CRCON. We kept our existing HLL game server throughout.

## What we hosted

We first installed CRCON on Oracle Cloud, then moved production to an OVH VPS. A clan with suitable hosting can skip the second move. Our VPS also runs two Discord bots and two websites, so these figures describe our setup rather than a minimum requirement.

Ubuntu 26.04 LTS • 6 vCPUs • 12 GB RAM • 100 GB storage
CRCON v12.4.0 • Docker Compose • PostgreSQL 18 • Redis • Cloudflare Tunnel

## What we preserved

**Historical data — Records**

- Previous CRCON matches — 2,770

- Imported Bifrost matches — 523

- Total matches at final transfer — 3,304

- Player statistics records — 182,247

- Unique player identities — 69,828

- Imported Bifrost kills — 117,912

- Imported Bifrost deaths — 121,891

The two historical collections totalled 3,293 games. CRCON recorded another 11 before the final transfer. We checked the counts again after restoring the database on OVH.

[View 7DR public statistics](https://7drstats.hllfrontline.com/)

[Browse the combined match history](https://7drstats.hllfrontline.com/games)

# Before you disconnect Bifrost

## 1. Obtain and verify your export

Request a complete export for each HLL server while you still have access. Ask for match IDs, dates, durations, maps, player IDs, individual statistics and match reports. Confirm the time zone, last included game and date access ends.

Our ZIP included matches.csv, player_matches.csv and JSON files under match_reports/HLL/. Keep the original private. Check a recent game and an older one against Bifrost, then request any missing dates.

Save VIPs and expiry dates, bans, admin permissions, map rotations, voting rules, broadcasts, moderation settings, webhooks and Discord links separately. Record which system controls each task.

## 2. Prepare a secure host

Get the RCON address, port and password from your game host. Check whether the host needs to allow the new VPS address. Set up SSH keys, a firewall, security updates and backups. Follow the installation instructions for your chosen CRCON release and record the version.

[Official CRCON installation guide](https://github.com/MarechJ/hll_rcon_tool/wiki/Getting-Started-%E2%80%90-Installation)

[CRCON documentation and administration guides](https://github.com/MarechJ/hll_rcon_tool/wiki)

## 3. Check staff access and live data

Keep PostgreSQL and Redis private. We used Cloudflare Tunnel for HTTPS access to the admin panel and public scoreboard. Give staff individual logins and bots separate credentials. Keep secrets and backup archives out of Git and Discord.

Leave overlapping automation off. Confirm an admin can log in, the current map is correct, a known player appears and a new game event reaches CRCON. Check the public scoreboard as a visitor.

## 4. Decide whether to import history

You can start recording new games and retain the export for later. To bring older matches into CRCON, we built custom Python and SQL scripts and rehearsed the import against an isolated database copy. Our checks expected 523 Bifrost matches and must be adapted for another clan’s export.

# Import, switch over and verify

## 5. Reconcile historical records

We filtered out HLLV and empty matches, checked for duplicates and overlapping games, and matched reports by server and match IDs. We reconciled players using stable IDs, preserved existing CRCON game IDs and mapped each imported Bifrost UUID to its new CRCON link.

Only 22 of 47 old War Diary links had an exact match on our server. Some games were played away. Keep cached results and original links until you verify a replacement. Compare player totals, kills, deaths and sample scoreboards before importing into production. Take a fresh backup first.

## 6. Test Discord and admin workflows

We converted RatBot to the CRCON API for game state, player lists, killfeed, VIPs, admin permissions, maps, voting and match statistics. In a quiet window, test a map change and selected middle objective. Restore the intended rotation and confirm the next map before enabling voting.

Our custom Discord integration gives Basic Trained members permanent VIP and removes managed VIP when they lose the role. We matched 102 of 113 members. The remaining 11 need identity checks. Agree how to handle manual grants and test both grant and removal with a volunteer.

## 7. Hand over control once

Tell staff when to switch. Capture the final games and disable Bifrost voting, rotation, broadcasts, moderation and VIP jobs. Disconnect Bifrost, enable the CRCON equivalents and update Discord links. Run one copy of each bot. If you need to roll back, stop the new automation first and preserve any new data.

## 8. Prove you can recover

Back up PostgreSQL, scoreboard data, bot databases, settings and secrets. Keep a protected copy away from the live host. Restore a copy in isolation and compare totals. Reboot during a quiet window and check the game, websites, bots and scoreboard. Our bot initially received HTTP 502 while CRCON started. Its automatic retry succeeded 15 minutes later.

## 7DR status on 21 December 2026

OVH is live and the old Oracle services are disabled. We still need to confirm the first OVH recovery point, check a populated match, review the single-map rotation and resolve the 11 identities. We plan to request Bifrost account closure at month end. Disconnection alone does not cancel billing.
