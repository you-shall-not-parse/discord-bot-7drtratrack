# 7DR Hell Let Loose Clan Bot

This bot runs from `main.py` and loads feature cogs from `cogs/`.

This README is the short summary of the bot and its features.
For more detailed usage notes, see `COG_HOWTO.md`.

This repo also contains the HLL Frontline personnel dashboard and reverse-proxy
configuration for the dashboard and separately hosted historic-stats site.

## Code Location

Repository:

- `https://github.com/you-shall-not-parse/discord-bot-7drtratrack`

## Background

The bot started as a single-purpose Python script for infantry trainee tracking.

Over time it was expanded into a modular bot that loads multiple cogs from `cogs/`, so new features can be added without turning `main.py` into one giant script.

The main public-safe idea is simple:

- the Discord application and bot user are created in the Discord Developer Portal
- the token is stored outside the repo, usually in `.env`
- `main.py` starts the bot and loads the feature cogs
- the cogs contain the real server features

No sensitive secrets should ever be kept in the public README or committed into the repository.

## File Structure

Current high-level layout:

```text
discord-bot-7drtratrack/
├── main.py
├── .env
├── README.md
├── COG_HOWTO.md
├── data_paths.py
├── state_io.py
├── requirements.txt
├── config/
│   ├── common.py
│   ├── clannames.json
│   ├── presets.json
│   └── squadup_config.json
├── cogs/
│   ├── quick_exit.py
│   ├── raid.py
│   ├── outofoffice.py
│   ├── applyroletomessage.py
│   └── ...other cogs
├── data/
│   ├── scoreboard_font.ttf
│   ├── AlegreyaSC-Bold.ttf
│   ├── AlegreyaSC-Regular.ttf
│   └── ...runtime state files
└── liberationapp/
	└── historic-stats proxy configuration
```

What each part is for:

- `main.py`: the entrypoint you run; loads the bot and its cogs
- `liberationapp/frontend/`: the no-build HLL Frontline website served by the bot
- `.env`: local secrets such as the bot token; not for public sharing
- `config/`: shared static config and common constants
- `cogs/`: modular Discord features
- `data/`: state files, logs, mappings, fonts, and generated bot data
- `README.md`: public-safe summary and structure overview
- `COG_HOWTO.md`: longer user/staff guide for each cog
- `liberationapp/`: HLL Frontline frontend, Caddy configuration, and deployment notes

## Hosting Model

The bot can be run locally for testing or hosted 24/7 on a VPS.

Typical setup:

- edit code in GitHub or locally
- pull updates to the server with `git pull`
- keep secrets in `.env`
- run the bot under a service manager such as `systemd`
- restart the service after pulling code changes

That keeps the bot process persistent without exposing secrets in the repository.

## Run

For a fresh Ubuntu VPS, follow [the migration and installation guide](deploy/README.md).

Use Python 3.14 in a fresh virtual environment, install the pinned dependencies, and set `DISCORD_BOT_TOKEN`.

```powershell
python -m pip install -r requirements.txt
python main.py
```

On the Ubuntu deployment, install into the same environment used by the service:

```bash
cd ~/discord-bot-7drtratrack
venv/bin/python -m pip install -r requirements.txt
venv/bin/python -m pip check
```

The officer panel also needs `OFFICER_WEBSITE_PIN` in the server environment and
`data/7DR NCO and Admin Guide (1).pdf` (or under `BOT_DATA_DIR`). Its PDF renderer
is included in the requirements. The disabled legacy LoreCogV2 uses `pdf2image`
and additionally needs the Ubuntu `poppler-utils` package if enabled.

The 7DR bot uses CRCON for the Public HLL server. Configure `CRCON_PANEL_URL`
and `CRCON_API_KEY` privately, then run the [read-only checks](deploy/crcon-bot.md).
Use `RAID_HOME_STATS_URL` for the public scoreboard. Only Public is selectable.
Pending requests and timers for retired servers are never redirected to Public.

The extension list in `main.py` is the source of truth. Extensions are loaded
independently, so a failed optional feature is logged without preventing healthy
features from starting. Slash commands are synchronized once during startup.

## Logs

- Main bot log: `bot.log.txt`
- Website access and claimed-name login audit log: `bot_web.log` (5 MB rotation, three backups)

## What The Bot Covers

- Admin utilities and controlled announcements
- Roster, signups, trainee tracking, and roll calls
- Event displays, content posting, greeting flows, and embeds
- HLL scoreboards
- War Diary kills leaderboard on the website and `/wardiary_leaderboard`, with staff corrections through `/wardiary_edit`
- Monthly three-page Desert Rat posters in the [7DR results channel](https://discord.com/channels/1097913605082579024/1097984095411253279) at 09:00 UK time on the 1st. Use `/diaryboard month:Dec 2026` for a separate copy.
- HLL Records ratings for linked Basic Trained members. View Global Ratings and Player Progression on HLL Frontline, or select **My Performance** on the Discord panel for your private summary. Back up `data/hll_ratings.db` to keep daily history.
- LOA, birthdays, certificates, and other clan support workflows

Diplomat onboarding asks for clan name, acronym, and preferred name by DM, posts
the answers to NCO, and sets the member's server nickname to `[ACRONYM]Name`.
The bot needs Manage Nicknames and a role above the member to change their nickname;
if that fails, it still reports their answers and the failure to NCO.

Members with the **Administration** or **7DR-SNCO** role can use
`/push_reaction_roles category:Play Style channel:#channel` to post a single
directory section in a channel they can access and send to. HLL rank, play style,
community team, and birthday sections are available. These reminders use the same
role and birthday handlers as the master directory. Each expires after seven days,
including across bot restarts, and its controls are removed within the next minute
while the bot is online. Expiration preserves members' selected roles.
The optional `text` argument adds up to 2000 characters to the embed, and every
post identifies its initiator. Set `mention_everyone:true` to send an `@everyone`
ping above the embed; both the initiator and bot need Mention Everyone permission
in that channel. Pings default to off.

## Loaded Cogs

`main.py` currently loads the following:

- `quick_exit`
- `bulkrole`
- `certify`
- `recruitform`
- `EmbedManager`
- `SquadUp`
- `eventscalendar`
- `event_map_requests`
- `contentfeed`
- `discordgreeting`
- `trainee_alert`
- `echo`
- `HLLInfLeaderboard`
- `HLLArmLeaderboard`
- `GameMonCog`
- `multi_trainee_tracker`
- `t17_role_index`
- `rollcall`
- `frontline_web`
- `nameshame`
- `outofoffice`
- `wardiary`
- `t17lookup`
- `t17serveradmin`
- `applyroletomessage`
- `supporters_embed`
- `raid`
- `rosterizer`
- `rank_directory`
- `hll_maps`
- `mapvote`

## Other Repo Content

- `liberationapp/`: personnel dashboard frontend and reverse-proxy configuration
- `cogs/`: Discord bot features loaded by `main.py`
- `config/`: shared config files and shared constant definitions
- `data/`: bot state, logs, fonts, and generated files
- `state_io.py`: shared atomic JSON persistence for runtime state
- `requirements.txt`: pinned Python dependencies

## HLL Frontline Website

The bot serves the live HLL Frontline dashboard on `127.0.0.1:7020` by default.
It mirrors roll-call attendance and Infantry, Recon, and Armour trainee progress,
and includes an authenticated Registered Building Inspector form that sends an
infringement description and image to the configured Discord channels. An outbound-only
Cloudflare Tunnel publishes it at `hllfrontline.com`; historic stats remain at
`7drstats.hllfrontline.com/games`. The dashboard requires the shared `APPPIN`
configured in `.env`. See [Frontline deployment](liberationapp/DEPLOYMENT.md).
