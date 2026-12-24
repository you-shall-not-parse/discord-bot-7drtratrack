# 7DR public stats overlay for CRCON v12.4.0

The public site uses the supplied Desert Rats image. The match history table shows a Clans column after Result. Allies appear on the left and Axis on the right. Each tag needs at least 16 players on that side in that match. Counts represent unique player records across a match, not simultaneous player counts. Unknown sides are excluded. An empty cell shows a dash.

A recognised tag at the start of the match name takes priority over the soldier profile. Current profile tags can differ from historical membership. CRCON uses unit history and falls back to weapon evidence, so old imports can have partial coverage. No player names, membership lists or player IDs are added to the API response.

## OVH deployment

Transfer 7DR-CRCON-Stats.tar.gz into /home/ubuntu using WinSCP. In a quiet window run as ubuntu:

    cd ~
    tar -xzf 7DR-CRCON-Stats.tar.gz
    bash ~/7dr-stats-v124/install.sh

This adds compose.7dr.yaml, sets COMPOSE_FILE in ~/crcon-live/.env and recreates only backend_1 and frontend_1. The admin and stats pages and bot API may briefly be unavailable. It leaves PostgreSQL, Redis, supervisor, Discord services and the old Compose override alone. It checks the installed image tags and patches a copy of the running API file. The original image is unchanged. It checks the local history page, PNG and match API and attempts automatic rollback on failed startup or HTTP verification.

Refresh /games with Ctrl+F5. Check a known match against its scoreboard. For an explicit rollback run:

    bash ~/7dr-stats-v124/install.sh rollback

This removes the file selection line and recreates those two services from the original configuration. The overlay is local to this Compose project. Commands with explicit -f flags must include all three files to retain it. Roll back before upgrading CRCON, then rebase and rebuild for the new release. Do not mount an old API file on a new backend.

## Rebuilding from source

Use a clean checkout of MarechJ/hll_rcon_tool at v12.4.0 (758421ca741c7473fd42c0c4e23e1c2a563133f3). In the 7DR repository run python deploy/crcon_stats/prepare.py frontend /path/to/rcongui_public once. From that frontend directory use Node 22, npm ci --ignore-scripts, npx tsc --noEmit and npx vite build --assetsDir 7dr. Run python deploy/crcon_stats/package_stats.py /path/to/hll_rcon_tool from the 7DR repository. CRCON's MIT licence is included in the archive. The artwork remains separate from the upstream licence.
