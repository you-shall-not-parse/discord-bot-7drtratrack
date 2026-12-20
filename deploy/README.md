# Moving 7DR to an Ubuntu VPS

The 7DR process runs the Discord bot and Frontline dashboard together. CRCON, the League bot, the historic-stats site and Cloudflare Tunnel have separate installation and backup requirements.

For the complete OCI to OVH move, follow [the OVH transfer guide](ovh-transfer.md). It preserves the installed service paths and covers CRCON and both bots.

## Install the application

For a fresh Ubuntu 26.04 installation, run the following from an administrator account. Use a private working directory owned by the service user because several cogs persist files relative to the project root.

```sh
sudo apt-get update
sudo apt-get install -y git python3.14 python3.14-venv ca-certificates
sudo adduser --system --group --home /opt/7dr-bot seven-dr
sudo -u seven-dr git clone https://github.com/you-shall-not-parse/discord-bot-7drtratrack /opt/7dr-bot
cd /opt/7dr-bot
# Deploy the revision containing this guide before continuing.
sudo -u seven-dr python3.14 -m venv .venv
sudo -u seven-dr .venv/bin/python -m pip install -r requirements.txt
sudo -u seven-dr .venv/bin/python -m pip check
sudo install -m 0600 -o seven-dr -g seven-dr .env.example .env
sudoedit .env
sudo install -m 0644 deploy/7dr-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
```

Configure the Discord token and retain the guild's member, presence and message-content intents in the Discord developer portal. Restore existing secrets privately. Frontline requires APPPIN (at least eight characters) and the Turnstile secret for the site's existing key and hostname. Restore the separate staff and officer PINs. For Public, enter the new CRCON API base URL including `/api/` and its API key. Use HTTPS for requests crossing the network. CRCON is the sole server API. Install and validate CRCON separately before enabling game administration.

## Move existing state

1. Inventory the old service's working directory, environment overrides and effective BOT_DATA_DIR. Back up the complete old application directory privately, including ignored files, modified config, root-level runtime files and the data directory. Include any external data directory. Keep this backup off the VPS. Do not commit credentials, membership records or databases.
2. Stop the old bot before the final copy so SQLite, workbook and JSON files are consistent. Copy live data and runtime files into the corresponding paths in the new checkout, including SQLite sidecars if present. Preserve new application code and shipped assets. Use an encrypted transfer and set restored files to be readable and writable by seven-dr only where required. Restore the old .env values selectively, keeping the new CRCON settings. Recreate the virtual environment on the target rather than copying it.
3. Start the new service and check the journal for **every** extension's load result. The process can stay up after an optional extension fails. Verify a read-only Discord command, live Public game state, website login and existing roster data before changing the tunnel origin.

```sh
sudo systemctl enable --now 7dr-bot
sudo journalctl -u 7dr-bot -n 200 --no-pager
curl --fail http://127.0.0.1:7020/api/health
```

Configure the tunnel on the new host for Frontline on loopback port 7020. CRCON serves stats on 8091 and the admin panel on 8090. Avoid directing traffic to the new connector until every origin assigned to it works there. Allow only one running instance per Discord token. For rollback, stop the new service, preserve any new writes, reconcile state, then restart the old service and restore the old tunnel route.

## League bot

Deploy the separate league-bot checkout with its own user, token, virtual environment and working directory. Install both manifests with `python -m pip install -r packages.txt -r league_web/requirements.txt`. Set LEAGUE_BOT_TOKEN in its own .env. Its main.py serves both Discord and the website on loopback port 7030. Stop the old writers before copying the full live data directory (including league.db and sidecars), its environment, and league_web/rulebook.json. Preserve any LEAGUE_DATA_DIR override. Follow the League repository's README for the league_storage migration and verify fixture counts before switching leaguebot.service and its tunnel.
