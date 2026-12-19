"""Check a private OCI application backup before transfer, without extracting it."""
import argparse
import hashlib
from pathlib import Path
import tarfile


def verify(archive):
    checksum = archive.with_name(archive.name + ".sha256")
    expected = checksum.read_text().split()[0]
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("Backup checksum mismatch")

    required = {
        "home/ubuntu/crcon-live/.env",
        "home/ubuntu/crcon-live/compose.yaml",
        "home/ubuntu/crcon-live/compose.override.yaml",
        "home/ubuntu/crcon-live/config/redis.conf",
        "home/ubuntu/league-bot/.env",
        "home/ubuntu/league-bot/main.py",
        "home/ubuntu/discord-bot-7drtratrack/.env",
        "home/ubuntu/discord-bot-7drtratrack/main.py",
        "etc/systemd/system/leaguebot.service",
        "etc/systemd/system/traineetrackpyth.service",
        "etc/systemd/system/cloudflared.service",
        "backup-data/manifest.json",
        "backup-data/postgres/crcon-live-postgres-1.dump",
        "backup-data/sqlite/home/ubuntu/league-bot/data/league.db",
        "backup-data/sqlite/home/ubuntu/discord-bot-7drtratrack/data/hll_stats.sqlite3",
    }
    sqlite_count = 0
    scoreboard = False
    with tarfile.open(archive, "r|gz") as tar:
        for member in tar:
            if not member.isfile() or not member.size:
                continue
            name = member.name
            required.discard(name)
            if name.startswith("backup-data/sqlite/"):
                with tar.extractfile(member) as stream:
                    if stream.read(16) != b"SQLite format 3\x00":
                        raise ValueError(f"Invalid SQLite header in {name}")
                sqlite_count += 1
                if name.startswith("backup-data/sqlite/var/lib/docker/volumes/") and name.endswith("/scoreboard.db"):
                    scoreboard = True
            if name.startswith("backup-data/postgres/") and name.endswith(".dump"):
                with tar.extractfile(member) as stream:
                    if stream.read(5) != b"PGDMP":
                        raise ValueError(f"Invalid PostgreSQL dump header in {name}")
    if not scoreboard:
        required.add("Docker scoreboard.db snapshot")
    if required:
        raise ValueError("Missing or empty backup entries: " + ", ".join(sorted(required)))
    print(f"Checksum, application files and database headers passed ({sqlite_count} SQLite snapshots).")
    print("Restore a separate copy to verify match totals and application data.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    verify(parser.parse_args().archive)
