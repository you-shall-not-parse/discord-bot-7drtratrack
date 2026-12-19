#!/usr/bin/env python3
"""Back up the traintrackerserv applications. Run as root."""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import time


HOME = Path('/home/ubuntu')
DESTINATION = HOME / 'oci-backups'
PROJECTS = [HOME / name for name in (
    'crcon-live', 'league-bot', 'discord-bot-7drtratrack'
)]
EXCLUDED = {'.git', '.venv', 'venv', 'node_modules', '__pycache__',
            'db_data', 'postgres_data', 'redis_data', 'logs', '.pytest_cache'}


def prune_backups(destination, keep=7):
    """Prune completed backup pairs after a new backup has been verified."""
    if keep < 1:
        raise ValueError('At least one backup must be retained')
    completed = []
    for path in destination.iterdir():
        checksum = path.with_suffix('.gz.sha256')
        if (re.fullmatch(r'backup-\d{8}T\d{6}Z\.tar\.gz', path.name)
                and path.is_file() and not path.is_symlink()
                and checksum.is_file() and not checksum.is_symlink()):
            completed.append(path)
    for path in sorted(completed, reverse=True)[keep:]:
        checksum = path.with_suffix('.gz.sha256')
        with path.open('rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        if checksum.read_text() != f'{digest}  {path.name}\n':
            raise RuntimeError(f'Checksum mismatch during retention: {path}')
        path.unlink()
        checksum.unlink()
        print(f'Removed expired backup: {path.name}', flush=True)


def run(arguments, **kwargs):
    return subprocess.run(arguments, check=True, **kwargs)


def sqlite_file(path):
    if not path.is_file() or path.is_symlink():
        return False
    with path.open('rb') as source:
        return source.read(16) == b'SQLite format 3\x00'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--without-liberation", action="store_true",
                        help="Use on a host where the old Liberation stack is retired")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit('Run with sudo python3 /usr/local/sbin/backup-oci.py')
    os.umask(0o077)
    account = pwd.getpwnam('ubuntu')
    with open('/run/lock/backup-oci.lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        DESTINATION.mkdir(mode=0o700, exist_ok=True)
        os.chown(DESTINATION, account.pw_uid, account.pw_gid)
        for project in PROJECTS:
            if not project.is_dir():
                raise RuntimeError(f'Missing application directory: {project}')

        names = ['crcon-live-postgres-1']
        if not args.without_liberation:
            names.append('liberationapp-postgres-1')
        containers = json.loads(subprocess.check_output([
            'docker', 'inspect', *names, 'crcon-live-supervisor_1-1'
        ]))
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        archive = DESTINATION / f'backup-{stamp}.tar.gz'
        partial = archive.with_suffix('.gz.partial')
        if archive.exists() or partial.exists():
            raise RuntimeError('A backup already exists with this timestamp')

        with tempfile.TemporaryDirectory(prefix='oci-backup-') as temporary:
            stage = Path(temporary)
            databases = stage / 'postgres'
            databases.mkdir()
            for container in containers[:-1]:
                name = container['Name'].lstrip('/')
                with (databases / f'{name}.dump').open('wb') as output:
                    run(['docker', 'exec', name, 'sh', '-ec',
                         'exec pg_dump -w -Fc -U "${POSTGRES_USER:-postgres}" '
                         '-d "${POSTGRES_DB:-${POSTGRES_USER:-postgres}}"'], stdout=output)
                with (databases / f'{name}.dump').open('rb') as source:
                    run(['docker', 'exec', '-i', name, 'pg_restore', '--list'],
                        stdin=source, stdout=subprocess.DEVNULL)

            # The scoreboard working databases live in a Docker named volume.
            scoreboard_mount = next(mount for mount in containers[-1]['Mounts']
                                    if mount['Destination'] == '/scoreboard_db')
            roots = PROJECTS + [Path(scoreboard_mount['Source'])]
            snapshots = []
            for root in roots:
                for directory, folders, files in os.walk(root):
                    folders[:] = [name for name in folders if name not in EXCLUDED]
                    for name in files:
                        path = Path(directory) / name
                        if not sqlite_file(path):
                            continue
                        target = stage / 'sqlite' / path.relative_to('/')
                        target.parent.mkdir(parents=True, exist_ok=True)
                        deadline = time.monotonic() + 180

                        def progress(status, remaining, total):
                            if time.monotonic() > deadline:
                                raise TimeoutError(f'SQLite snapshot timed out: {path}')

                        with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as source:
                            with sqlite3.connect(target) as output:
                                source.backup(output, pages=256, progress=progress)
                                result = output.execute('PRAGMA quick_check').fetchall()
                                if result != [('ok',)]:
                                    raise RuntimeError(f'SQLite check failed: {path}')
                        snapshots.append(str(path))

            sources = PROJECTS + [Path('/etc/systemd/system')]
            for optional in ('/etc/cloudflared', '/root/.cloudflared',
                             '/home/ubuntu/.cloudflared', '/etc/nginx',
                             '/etc/caddy', '/etc/cron.d', '/etc/crontab',
                             '/usr/local/sbin/backup-oci.py'):
                if Path(optional).exists():
                    sources.append(Path(optional))
            for name in ('ubuntu', 'root'):
                result = subprocess.run(['crontab', '-u', name, '-l'],
                                        capture_output=True, text=True)
                if result.returncode == 0:
                    (stage / f'{name}.crontab').write_text(result.stdout)
                elif 'no crontab for' not in result.stderr.lower():
                    raise RuntimeError(f'Could not read {name} crontab: {result.stderr}')

            manifest = {
                'created_utc': stamp, 'sqlite_sources': snapshots,
                'container_metadata': containers,
                'file_sources': [str(path) for path in sources],
                'postgres_format': 'pg_dump custom format, one database per application',
                'sqlite_restore': 'Restore snapshots to the original paths listed above '
                                  'while application writers are stopped. Named-volume '
                                  'paths must be mapped to the replacement volume.',
            }
            (stage / 'manifest.json').write_text(json.dumps(manifest, indent=2))

            def include(entry):
                if (any(part in EXCLUDED for part in Path(entry.name).parts)
                        or entry.name.endswith('.filepart')
                        or re.fullmatch(r'backup-\d{8}T\d{6}Z\.tar\.gz(?:\.sha256)?', Path(entry.name).name)):
                    return None
                original = Path('/') / entry.name
                if entry.isfile() and (entry.name.endswith(('-wal', '-shm', '-journal'))
                                       or sqlite_file(original)):
                    return None
                return entry

            try:
                with tarfile.open(partial, 'w:gz') as output:
                    for source in sources:
                        output.add(source, arcname=str(source.relative_to('/')),
                                   filter=include)
                    output.add(stage, arcname='backup-data')
                # Read every member to detect truncated or corrupt archive data.
                with tarfile.open(partial, 'r:gz') as check:
                    for member in check:
                        if member.isfile():
                            with check.extractfile(member) as source:
                                while source.read(1024 * 1024):
                                    pass
                with partial.open('rb') as source:
                    digest = hashlib.file_digest(source, 'sha256').hexdigest()
                partial.rename(archive)
                checksum = archive.with_suffix('.gz.sha256')
                checksum.write_text(f'{digest}  {archive.name}\n')
                for path in (archive, checksum):
                    os.chown(path, account.pw_uid, account.pw_gid)
                print(f'Backup complete: {archive}', flush=True)
                print(f'Size: {archive.stat().st_size / 1024**2:.1f} MiB', flush=True)
                prune_backups(DESTINATION)
            except BaseException:
                partial.unlink(missing_ok=True)
                raise


if __name__ == '__main__':
    main()
