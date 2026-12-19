"""Run as ubuntu on the OCI host. Only the freshly created clone receives writes."""
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

CONTAINER = "crcon-live-postgres-1"


def docker(program, *args, **kwargs):
    return subprocess.run(["sudo", "-n", "docker", "exec", "-i", CONTAINER,
                           "sh", "-ec", 'exec "$0" -w -U "${POSTGRES_USER:-postgres}" "$@"',
                           program, *args], check=True, **kwargs)


def main():
    os.umask(0o077)
    with zipfile.ZipFile(sys.argv[0]) as bundle:
        sql = bundle.read("rehearse.sql")
    # A command-specific NOPASSWD rule may allow docker but still prompt for sudo -v.
    # Test access with the actual read-only query before creating any backup files.
    size = int(docker("psql", "-XAt", "-d", "rcon", "-c",
                      "SELECT pg_database_size(current_database())",
                      stdout=subprocess.PIPE).stdout)
    if shutil.disk_usage(Path.home()).free < 4 * size + 2**31:
        raise SystemExit("Insufficient free space for snapshot and rehearsal")
    stamp = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
    db = "bf_rehearsal_" + stamp + "_" + secrets.token_hex(4)
    dump = backup("before-bifrost-" + stamp + "-")
    print("Creating isolated database:", db, flush=True)
    docker("createdb", "-T", "template0", db)
    with dump.open("rb") as stream:
        docker("pg_restore", "--single-transaction", "--no-owner", "--no-acl",
               "-d", db, stdin=stream)
    print("Restore passed. Importing into", db, flush=True)
    docker("psql", "-X", "-v", "ON_ERROR_STOP=1", "-P", "pager=off", "-d", db,
           input=sql, stderr=subprocess.PIPE)
    print("Rehearsal passed. Retained clone:", db, flush=True)


def backup(prefix):
    folder = Path(tempfile.mkdtemp(prefix=prefix, dir=Path.home()))
    print("Private backup folder:", folder, flush=True)
    dump = folder / "rcon.dump"
    partial = folder / "rcon.dump.partial"
    with partial.open("xb") as stream:
        docker("pg_dump", "-Fc", "-d", "rcon", stdout=stream)
    with partial.open("rb") as stream:
        subprocess.run(["sudo", "-n", "docker", "exec", "-i", CONTAINER,
                        "pg_restore", "--list"], stdin=stream, stdout=subprocess.DEVNULL,
                       check=True)
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    partial.rename(dump)
    (folder / "SHA256SUMS").write_text(digest + "  rcon.dump\n", encoding="ascii")
    subprocess.run(["sha256sum", "--check", "SHA256SUMS"], cwd=folder, check=True)
    return dump


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        if error.stderr:
            # COPY error context can include player identifiers.
            print(error.stderr.decode(errors="replace").split("CONTEXT:")[0][:600],
                  file=sys.stderr)
        sys.exit("Stopped. No production import was attempted.")
