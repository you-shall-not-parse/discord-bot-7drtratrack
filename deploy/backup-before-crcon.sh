#!/usr/bin/env bash
# Make an encrypted archive of explicitly selected paths. Run after quiescing writers.
set -euo pipefail
umask 077
if (( $# < 3 )); then
  echo "Usage: $0 GPG_RECIPIENT_FINGERPRINT OUTPUT_DIRECTORY /absolute/source [...]" >&2
  exit 2
fi
recipient=$1
destination=$(realpath -e -- "$2")
shift 2
[[ -d "$destination" ]] || exit 2
sources=()
for item in "$@"; do
  [[ "$item" = /* ]] || { echo "Expected an absolute source path" >&2; exit 2; }
  item=$(realpath -e -- "$item")
  if [[ "$item" = / || "$destination" = "$item" || "$destination/" = "$item/"* ]]; then
    echo "Choose individual sources and a destination outside them." >&2
    exit 2
  fi
  sources+=("${item#/}")
done
archive=$(mktemp --tmpdir="$destination" "pre-crcon-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXXXX.tar.gz.gpg")
trap 'rm -f -- "$archive"' EXIT
tar --acls --xattrs --numeric-owner --exclude=.venv --exclude=venv --exclude=__pycache__ \
  -C / -czf - -- "${sources[@]}" |
  gpg --batch --encrypt --recipient "$recipient" > "$archive"
trap - EXIT
(cd "$destination" && sha256sum -- "$(basename "$archive")" > "$(basename "$archive").sha256")
printf 'Encrypted archive: %s\n' "$archive"
