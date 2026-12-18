# Add CRCON alongside the existing Oracle services

Use a separate project directory and Compose project name. A fresh installation of the application needs no OS reinstall. Keep the existing tunnel routes, bots and legacy database in service while testing.

## Inventory and backup

Run on traintrackerserv. Keep inventory private. Docker inspection below lists mount locations only.

```bash
uname -m
nproc
free -h
df -h / /var/lib/docker
docker system df
docker stats --no-stream
sudo ss -lntp
docker ps --format 'table {{.Names}}\t{{.Ports}}'
docker compose ls
docker ps -aq | xargs -r docker inspect --format '{{.Name}} {{range .Mounts}}{{.Type}}:{{.Source}}->{{.Destination}} {{end}}'
systemctl list-units --type=service --state=running
```

Record both service units and drop-ins, working directories, environment-file locations, effective data directories, Docker Compose files and mounts, and tunnel origin mappings. Record remote-managed tunnel routes separately. A cloud boot volume's formatted capacity is distinct from free space; inspect the filesystem containing Docker's actual data root (`docker info --format '{{.DockerRootDir}}'`).

Take application-consistent database dumps first. For a PostgreSQL container use its actual database and role:

```bash
umask 077
docker exec "$PG_CONTAINER" pg_dump -Fc -U "$PG_USER" "$PG_DATABASE" > "$DUMP_DIR/history.dump"
pg_restore --list "$DUMP_DIR/history.dump" >/dev/null
```

DUMP_DIR must exist on private storage. Repeat for other databases and retain the roles/configuration needed to restore. Use a matching PostgreSQL client. For bot SQLite, JSON and workbook files, briefly stop the identified writer services before the archive and restart them immediately afterward, including if the backup fails. Omit live PostgreSQL data directories; include their validated dumps. Include separate mount targets and symlink targets explicitly. Source the production credentials privately.

Use the supplied Bash script with a trusted recipient public key present in the executing user's GPG keyring. Set the shell variables below to the actual paths discovered above. Append all relevant environment files, website data, Docker/tunnel configuration, service drop-ins and external data directories. Use an output directory outside all sources.

```bash
bash deploy/backup-before-crcon.sh "$RECIPIENT_FINGERPRINT" "$BACKUP_DIR" \
  "$BOT_7DR_DIR" "$LEAGUE_DIR" "$DUMP_DIR" "$COMPOSE_DIR" "$UNIT_7DR" "$UNIT_LEAGUE"
```

Transfer the encrypted archive and its checksum to independent storage. On the recovery machine verify the checksum, decrypt and extract to an empty directory, check bot databases with SQLite integrity_check and restore the PostgreSQL dump into a disposable database. Confirm match and fixture counts. Keep decryption keys outside the VPS. Before public cutover schedule recurring encrypted off-site backups covering CRCON PostgreSQL, bot databases, uploads and config; alert on failed runs and repeat the restore test.

## Stage one game server

Follow the [CRCON installation guide](https://github.com/MarechJ/hll_rcon_tool/wiki/Getting-Started-%E2%80%90-Installation) for the release being installed. Use a fresh directory. Set its RCON host, port, password and fresh application/database secrets there. The project's images support ARM64. Verify that the actual image tags you deploy include linux/arm64.

For a tunnel connector running on the host, first check that both ports are unused. In CRCON's own .env set:

```dotenv
RCONWEB_PORT=127.0.0.1:8090
PUBLIC_STATS_PORT=127.0.0.1:8091
RCONWEB_PORT_HTTPS=127.0.0.1:8092
PUBLIC_STATS_PORT_HTTPS=127.0.0.1:8093
```

CRCON v12.4.0 also passes port settings into the application. Its public-info endpoint expects numeric ports. Keep the loopback bindings above for Docker and add these service settings in `compose.override.yaml` beside `compose.yaml`:

```yaml
services:
  backend_1:
    environment:
      RCONWEB_PORT: "8090"
      PUBLIC_STATS_PORT: "8091"
      PUBLIC_STATS_PORT_HTTPS: "8093"
```

Verify the scoreboard API with `curl -fsS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8091/api/get_public_info`. A successful request to the home page alone only verifies the frontend.

If the connector is itself a bridged container, loopback inside it points to that container. Use a shared private Docker network and the appropriate frontend service names/ports, or a host-based connector. Keep PostgreSQL, Redis and both web ports private. Inspect all published ports in the rendered Compose configuration locally before startup; it may contain secrets.

```bash
docker compose -p crcon config --quiet
docker compose -p crcon pull
docker compose -p crcon up -d
docker compose -p crcon ps
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8090/
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8091/
```

Use separate temporary DNS names. Protect admin access and keep match automation disabled for the first match. Check live player counts, match completion, scoreboard history, both existing bots, memory, CPU and disk during peak play. To stop the trial, run `docker compose -p crcon stop` from its directory. Keep volumes for inspection.

## Historical match migration

The repeated domain in the handoff does not identify three distinct origins. Verify the actual legacy route and application version. Prefer a native database dump if the old service is CRCON. Restore into an isolated database running the matching version first, then follow that release's upgrade procedure. A public scoreboard URL alone cannot supply a complete database backup.

Retain the original Bifrost ZIPs. Inspect one representative archive and compare its schema, timestamps, identifiers and available statistics against the target release. Establish a repeatable import on a disposable copy with duplicate detection and recorded source-to-match mapping. Compare dates, maps, scores, player totals and duplicate counts. Confirm the same import can run twice without creating another match. Never overwrite the database collecting new matches with an old dump. Keep the legacy site available until the historical and live totals reconcile.
