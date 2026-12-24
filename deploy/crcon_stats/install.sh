#!/usr/bin/env bash
# Run as ubuntu from the unpacked 7DR bundle on OVH.
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
cd "$HOME/crcon-live"
test "$(hostname)" = vps-46518284 || { echo "Wrong host"; exit 1; }
compose() { sudo docker compose -p crcon-live "$@"; }
line='COMPOSE_FILE=compose.yaml:compose.override.yaml:compose.7dr.yaml'
restart() { compose up -d --no-deps --force-recreate --wait --wait-timeout 120 backend_1 frontend_1; }
rollback() {
    sed -i '\|^COMPOSE_FILE=compose.yaml:compose\.override\.yaml:compose\.7dr\.yaml$|d' .env
    restart
}
if [[ ${1:-} == rollback ]]; then
    grep -Fxq "$line" .env || { echo "7DR overlay not active"; exit 1; }
    rollback
    exit
fi
test -f compose.override.yaml
grep -qx 'TAGGED_VERSION=v12.4.0' .env || { echo "Requires CRCON v12.4.0"; exit 1; }
if grep -Eq '^[[:space:]]*(export[[:space:]]+)?COMPOSE_FILE=' .env || [[ -n ${COMPOSE_FILE:-} ]]; then
    echo "Compose file selection already set. Review before reinstalling."; exit 1
fi
for service in backend_1 frontend_1; do
    image=$(sudo docker inspect -f '{{.Config.Image}}' "$(compose ps -q "$service")")
    [[ "$image" == *:v12.4.0 ]] || { echo "Unexpected image $image"; exit 1; }
done
test -s "$src/dist/7dr/crusaders.png"
grep -q '/7dr/crusaders.png' "$src/dist/index.html"
work=$(mktemp -d "$PWD/7dr-stats-XXXXXXXX")
sudo docker exec "$(compose ps -q backend_1)" cat /code/rconweb/api/scoreboards.py > "$work/stock.py"
python3 "$src/prepare.py" backend "$work/stock.py" "$work/scoreboards.py"
cp -R "$src/dist/7dr" "$src/dist/index.html" "$work/"
chmod 644 "$work/scoreboards.py" "$work/index.html"
chmod -R a+rX "$work/7dr"
test ! -e compose.7dr.yaml || cp -p compose.7dr.yaml "$work/previous.yaml"
cat > compose.7dr.yaml <<EOF
services:
  backend_1:
    volumes:
      - $work/scoreboards.py:/code/rconweb/api/scoreboards.py:ro
  frontend_1:
    volumes:
      - $work/index.html:/var/www_public/index.html:ro
      - $work/7dr:/var/www_public/7dr:ro
EOF
compose -f compose.yaml -f compose.override.yaml -f compose.7dr.yaml config --quiet
printf '\n%s\n' "$line" >> .env
verify() {
    curl -fsS --max-time 15 http://127.0.0.1:8091/games | grep -q '/7dr/crusaders.png' || return 1
    curl -fsS --max-time 15 -o /dev/null http://127.0.0.1:8091/7dr/crusaders.png || return 1
    curl -fsS --max-time 30 'http://127.0.0.1:8091/api/get_scoreboard_maps?page=1&limit=10' |
        python3 -c 'import json,sys; m=json.load(sys.stdin)["result"]["maps"]; sys.exit(0 if m and all("clan_match" in g for g in m) else 1)'
}
if restart; then
    for attempt in {1..5}; do
        if verify; then echo "7DR stats installed and verified"; exit 0; fi
        sleep 4
    done
fi
echo "Checks failed. Restoring stock services."
rollback
exit 1
