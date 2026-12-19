"""Explicit one-time production run of the tested 7DR WW2 import."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
from zipfile import ZipFile

from bifrost_rehearse import backup, docker


def main():
    if sys.argv[1:] != ["--import-523"]:
        sys.exit("No changes. Use --import-523 only for the live 7DR import.")
    os.umask(0o077)
    with ZipFile(sys.argv[0]) as bundle:
        sql = bundle.read("live.sql")
    args = ("psql", "-X", "-v", "ON_ERROR_STOP=1", "-P", "pager=off", "-d", "rcon")
    size = docker(*args, "-Atc", "SELECT pg_database_size(current_database()) "
                  "WHERE to_regnamespace('bifrost_7dr') IS NULL",
                  stdout=subprocess.PIPE).stdout.strip()
    if not size:
        sys.exit("Import schema already present. No changes. Check prior results.")
    if shutil.disk_usage(Path.home()).free < 4 * int(size) + 2**31:
        sys.exit("Insufficient free disk space")
    backup("before-bifrost-live-")
    print("Starting the live transaction.", flush=True)
    try:
        docker(*args, input=sql, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as exc:
        print(exc.stderr.decode(errors="replace").split("CONTEXT:")[0][:600], file=sys.stderr)
        sys.exit("Import was not confirmed. Check the database before retrying.")
    print("LIVE IMPORT COMMITTED. Do not rerun.", flush=True)
    docker(*args, "-c", """SELECT count(DISTINCT map_id) AS imported_games,
        count(*) AS stats,sum(kills) AS kills,sum(deaths) AS deaths
        FROM public.player_stats JOIN bifrost_7dr.match_source USING(map_id)""")
    backup("after-bifrost-live-")
    print("Post-import backup verified.")


if __name__ == "__main__":
    main()
