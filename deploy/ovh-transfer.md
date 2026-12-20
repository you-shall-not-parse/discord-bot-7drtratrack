# Move 7DR from OCI to OVH Ubuntu

Use the existing /home/ubuntu paths for both bots, crcon-live and the two bot service units. Run the inventory first on OVH. Confirm the username, Ubuntu release, CPU architecture, Python version, disk and occupied ports. The archive checker uses Python 3.11 or newer. Use Ubuntu 26.04's Python 3.14 for both bot environments.

```bash
id -un
cat /etc/os-release
uname -m
python3 --version
df -h /
sudo ss -lntp
```

## Prepare while OCI stays live

1. Install Git, Python with venv, cron, Docker Engine with Compose, and cloudflared on OVH. Keep the new tunnel connector and bot services stopped. Keep SSH access available. Bind application ports to loopback.
2. Check the existing tunnel routes in Cloudflare. Frontline uses 7020, League uses 7030, 7dradmin uses 8090 and 7drstats uses 8091. Check for other routes, especially 8080 and 8081, before retiring the old Liberation stack. If those ports still serve traffic, recover its Compose and build files separately before switching. The backup includes its PostgreSQL dump on OCI.
3. Check the HLL host's RCON allowlist for the new OVH IP. Disable Bifrost map rotation, voting, broadcasts and VIP automation. Save any final Bifrost exports before disconnecting its RCON integration. Keep the old exports privately.
4. After publishing the changes, update the OCI checkout. Take a fresh backup there using the repository script. Use the default mode while Liberation PostgreSQL is running.

```bash
cd ~/discord-bot-7drtratrack
git pull --ff-only
sudo python3 deploy/backup-oci.py
archive=$(ls -t "$HOME"/oci-backups/backup-*.tar.gz | head -1)
python3 deploy/verify_transfer.py "$archive"
```

Transfer the reported archive and matching .sha256 via WinSCP into a private directory outside Git. Include deploy/verify_transfer.py. Treat the archive as a credential store. Verify again on OVH. Use a separate staging directory for every rehearsal and final restore. Substitute the actual filename below.

```bash
umask 077
archive="$PWD/backup-YYYYMMDDTHHMMSSZ.tar.gz"
stage=$(mktemp -d "$HOME/restore-XXXXXX")
python3 verify_transfer.py "$archive" &&
  sudo tar -xzf "$archive" -C "$stage" --no-same-owner
```

## Restore rehearsal

- Inspect the private backup-data/manifest.json locally. Rehearse in a separate Docker project with only PostgreSQL running and a fresh database. Use PostgreSQL 18 for CRCON. Check the running version on OCI before selecting CRCON images for OVH. Pin the matching release, previously v12.4.0, in TAGGED_VERSION. Pull native images and build fresh venv directories on OVH.
- Copy crcon-live from staged home/ubuntu, including .env, compose.override.yaml, config, certificates and supervisor data. Preserve RCONWEB_API_SECRET and the existing database credentials. Keep .env private and config/redis.conf readable to container Redis. Check Compose port bindings before starting any web service. Keep CRCON's RCON workers stopped during the rehearsal.
- For a fresh final project use the following from ~/crcon-live. Use a distinct project name and directory during rehearsal. Confirm the database is empty before restoring. Stop on any error.

```bash
(
  set -euo pipefail
  project=crcon-live
  sudo docker compose -p "$project" up -d --wait postgres
  sudo cat "$stage/backup-data/postgres/crcon-live-postgres-1.dump" |
    sudo docker compose -p "$project" exec -T postgres sh -ec       'exec pg_restore -w --single-transaction --no-owner --no-acl -U "${POSTGRES_USER:-postgres}" -d rcon'
  sudo docker compose -p "$project" exec -T postgres sh -ec     'exec psql -X -w -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-postgres}" -d rcon' <<'SQL'
SELECT (SELECT count(*) FROM map_history) AS matches,
       (SELECT count(*) FROM player_stats) AS stats,
       (SELECT count(*) FROM bifrost_7dr.match_source) AS imported;
SQL
)
```

Compare with the same query on OCI. The December import established 3,294 games, 182,238 stat rows and 523 imported matches. Use the current source counts for the final comparison.

### OVH bot environments

After checking out the updated repositories on OVH, run as ubuntu in fresh directories. Leave both services stopped. Never copy the OCI virtual environments. League's packages.txt includes the website requirements.

```bash
(
  set -eu
  for pair in discord-bot-7drtratrack/requirements.txt league-bot/packages.txt; do
    cd "$HOME/${pair%/*}"
    test ! -e venv || { echo "Review existing $PWD/venv before proceeding"; exit 1; }
    python3.14 -m venv venv
    venv/bin/python -m pip install --only-binary=:all: -r "${pair##*/}"
    venv/bin/python -m pip check
    venv/bin/python -c 'import sys, discord, aiohttp, audioop, PIL; print(sys.version, discord.__version__)'
  done
)
```

## Final transfer and cutover

1. During a quiet window stop the OCI bot services, CRCON application writers and any remaining Liberation writers. Leave PostgreSQL running and keep stopped containers for backup inspection. Pause the backup timer during the final copy. Repeat the backup and verification steps. Restore this final snapshot into a fresh production database once.
2. Clone both bot repositories into their existing paths at the deployed revisions. Overlay private configuration, data and runtime assets from the final staging directory. Restore every backup-data/sqlite/home/ubuntu snapshot to its corresponding path under /home/ubuntu while the bots are stopped. Include the League rulebook and any separately configured external data paths. Verify file ownership and write access for ubuntu. Follow the OVH bot environments section for fresh checkouts. Verify the Python version and run pip check for both services.
3. Inspect the staged traineetrackpyth.service and leaguebot.service and install those units with the restored venv paths. Review drop-ins and environment files. Restore only needed units. Create the CRCON scoreboard_db volume via Compose by creating supervisor_1 without starting it. Inspect its /scoreboard_db mount and copy the corresponding backup-data/sqlite/var/lib/docker/volumes snapshot into the new volume while stopped. Compare filenames and permissions.
4. Stop the old tunnel connector before activating the new connector. Start the OVH CRCON project, check supervisorctl status scoreboard and run venv/bin/python deploy/check_crcon.py from the 7DR checkout. Start one copy of each bot. Check the local Frontline health endpoint, League, CRCON admin login, game history, Discord commands and tunnel routes. Use the updated CRCON roster and objective diagnostics during a populated match.
5. Install deploy/backup-oci.py as /usr/local/sbin/backup-oci.py and the backup units on OVH. For a host with Liberation retired, add the following drop-in with sudo systemctl edit oci-backup.service.

```ini
[Service]
ExecStart=
ExecStart=/usr/bin/python3 /usr/local/sbin/backup-oci.py --without-liberation
```

Run sudo systemctl daemon-reload, start oci-backup.service, verify its archive and test a restore. Enable oci-backup.timer with --now. Keep a manual off-host copy. If rolling back, stop the OVH writers and connector, preserve and reconcile new data, then resume OCI services and the old tunnel. Retain OCI until the OVH restore and live checks pass.
