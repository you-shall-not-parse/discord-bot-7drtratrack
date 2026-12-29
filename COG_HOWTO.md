# Cog How-To Guide

This file is the user-facing companion to `README.md`.

Each section explains three things:
- what the cog is for
- how members or staff normally use it
- rules or limitations that matter in practice

## The Zero Regiment

Use the last menu in **add-some-roles** to join or leave. The access role is visible on your Discord profile. Joining gives you the private chat without putting you on the leaderboard. Losing channel access excludes you from future boards. Previous posts remain in the chat.

Check-ins and resets update the latest board in place. Earlier boards remain snapshots. Use `/thezeroboard` inside the private chat for a fresh board. The bot also posts every Monday at 09:00 UK time, catching up later that Monday if it was offline. Each board shows the top ten positive results in each category.

- **Submit stats** records your current consecutive days and your running total of 0% beers. Enter the full total and leave unchanged fields blank. The beer count carries over from year to year.
- **Reset streak** asks for private confirmation. You keep your beer count and all earned awards.
- **Review a drink** shares your name, review and optional image with the group.
- **My achievements** shows earned awards and remaining milestones privately. Public award roles start off. Under **Award roles**, choose **Auto-show highest award** to display your highest unlocked award across both categories. You can also select a shortlist and display only its highest award, or hide all awards. Hide awards before leaving if you want them removed.

From highest to lowest, the order is Iron Cross of Endurance, Zero Percent Hero, Endurance Medal, Boozeless Brigadier, Campaign Star, Designated Marksman and Patrol Ribbon.

Discord administrators and members with the 7DR administration role (`1213495462632361994`) can use `/zerostats` in the private channel. Choose a member and enter replacement totals for `days`, `beers` or both. Omitted totals stay unchanged. To clear both totals, choose `reset:True` on its own. Check the private preview and confirm within two minutes. The latest board updates without a separate announcement. Corrections can unlock new awards. Lowering or resetting totals preserves earned awards and display preferences.

Staff manage privacy in Discord for channel `1587148390238789766`. Anyone with channel access can use the board, including members without the Zero Regiment role. The bot leaves channel permissions unchanged. Grant the Zero Regiment role access in Discord for self-service membership. The bot needs View Channel, Read Message History, Send Messages, Embed Links and Attach Files, plus Manage Roles and a position above the access and award roles for role assignment. Keep `zero_regiment.db` in the persistent bot data directory private.

## `hllv_names.py`

Overview: Maintains a public directory that maps Discord members to their HLLV in-game names.

Slash commands: none.

How to use: In channel `1544114339609575475`, choose **Add or update my HLLV name** from the dropdown and enter the name in the private form. Choose **Delete my HLLV name** to remove it. Use **Search users** to privately search the directory by Discord nickname, username, user ID, or HLLV name. The directory refreshes automatically after each change.

Rules and notes: Each Discord account can save one HLLV name. Re-entering a name replaces the existing value. Names are limited to 64 characters, and all controls and confirmation messages are private to the member using them. The main directory embed uses `data/map_images/HLLV Image2.webp` as its image.

## `botadmin.py`

Overview: Bot control for the owner or bot admins.

Slash commands: `/shutdown`, `/restart`, `/reload_cog`, `/git_pull`.

How to use: Use `/shutdown` to stop the bot, `/restart` to restart it after maintenance or a bad state, `/reload_cog` to reload a specific cog, and `/git_pull` to pull the latest code on the server.

Rules and notes: Treat these as live-service controls. They are not normal member commands and should only be used when you really want to interrupt or reload the bot.

## `rosterizer.py`

Overview: Controls when the roster can or cannot be edited.

Slash commands: `/lockroster`, `/unlockroster`, `/clearroster`.

Use `/clearroster` to remove the HellEU S5 role from all current holders. The same admins who can lock the roster can confirm the private prompt within 60 seconds. If the membership changes before confirmation, run the command again. The bot keeps the lock setting and other roles intact. It reports failed removals separately from problems updating the roster post.

The bot needs Manage Roles and a role above HellEU S5. In channel `1459904650831724806`, check View Channel, Read Message History, Send Messages and Embed Links. If the post fails after roles are removed, restore access and refresh the roster by running the command again with zero members.

How to use: Use `/lockroster` when a roster is final and `/unlockroster` when changes are allowed again.

Rules and notes: Locking should be used once staff want consistency. Unlock only when changes are genuinely open again, otherwise people will assume the published roster is still flexible.

## `rank_directory.py`

Overview: Maintains a highest-to-lowest directory of members holding the configured General Staff, Command Staff, SNCO, NCO, and Junior Enlisted rank roles.

Slash commands: none.

How to use: Read the persistent rank-by-rank count breakdown in channel `1098316982459314279`, or open its HTML attachment for the complete grouped member-name directory. Both update automatically at startup and after tracked rank or display-name changes.

Rules and notes: Discord publishes only rank labels and member counts; names appear only in the HTML attachment and never as mentions. Bots are excluded, empty ranks remain visible, and the Discord channel uses one managed message to avoid clutter.

## `hll_maps.py`

Overview: Posts one of the bot's bundled Hell Let Loose tactical overview maps in the channel where it is requested.

Slash commands: `/map`.

How to use: Run `/map`, choose a map from the `map` list, and submit the command. The selected tactical map is posted publicly in the current channel.

Rules and notes: Every member can use this command; it has no rank or staff-role restriction. Images are read from `data/tac_maps`; the six `wdeva`–`wdevf` placeholders are excluded. Discord channel permissions still determine whether the member can use application commands and whether the bot can post in the destination channel.

## `quick_exit.py`

Overview: Supports the fast leave or exit path for members.

Slash commands: none exposed here in the current bot loadout.

How to use: Use this when someone needs the short offboarding route instead of a manual staff conversation.

Rules and notes: This is an operational flow, not a public feature to spam. It should follow whatever your server already treats as the correct leaving process.

## `bulkrole.py`

Overview: Applies prebuilt role bundles in one step.

Slash commands: `/bulk-role`.

How to use: Use `/bulk-role` to give one user a saved preset of roles, usually during onboarding or qualification updates.

Rules and notes: Only use presets that match your staff process. Bulk role tools are fast, so mistakes spread fast too.

## `bulkdelete.py`

Overview: Lets the two approved users delete messages from the current channel within a selected UK date and time window while preserving messages marked with ✅.

Slash commands: `/bulkdelete`.

How to use: Run `/bulkdelete date:13/08/2026 from:18:00 to:20:30` in the channel to clean. Review the ephemeral message counts and its start and finish message links, then choose **Delete messages** or **Cancel**.

Rules and notes: Only users in the cog's ALLOWED_USER_IDS can use it. A single operation can delete at most 30 messages; choose a smaller time range if more are found. The finish minute is inclusive. Messages sent by RatBot are always excluded. The bot re-checks ✅ reactions after confirmation, skips every message carrying that emoji, and DMs a text transcript of messages it successfully deleted. The bot needs View Channel, Read Message History, and Manage Messages in the channel. Messages older than Discord's 14-day bulk-delete limit are deleted individually and may take longer.

## `certify.py`

Overview: Generates a certificate image for a member.

Slash commands: `/certify`.

How to use: Use `/certify` and fill in the requested details.

Rules and notes: Check the spelling, date, and recipient before sending. This is one of the cogs where clean input matters more than speed.

## `recruitform.py`

Overview: Handles recruit intake and the review flow.

Slash commands: none exposed here in the current bot loadout.

How to use: Direct recruits into the form flow and let staff review the output inside Discord.

Rules and notes: This should be the standard path if you want consistent recruit handling. Avoid splitting people between multiple unofficial intake methods.

## `EmbedManager.py`

Overview: Keeps important static embeds up to date.

Slash commands: none. Text command: `!sync_embeds`.

How to use: A member with **Manage Server** can use `!sync_embeds` in the guild after changing managed embed text, layout, or destinations.

Rules and notes: This is mainly a maintenance tool. Members usually read the embeds rather than interact with this cog directly.

## `SquadUp.py`

Overview: Creates event signup posts for squads and crews.

Slash commands: `/squadup`, `/squadupmulti`, `/crewup`.

How to use: Use `/squadup` for one squad, `/squadupmulti` for several squads, and `/crewup` for armour crew signups.

Rules and notes: Pick the command that matches the event structure. If the event is simple, keep the signup simple. Overcomplicated signup boards make people stop responding.

## `eventscalendar.py`

Overview: Builds and refreshes the public Discord event display.

Slash commands: none exposed here in the current bot loadout.

How to use: Members read it as the current event board. Staff keep scheduled events accurate and the cog refreshes automatically. Long calendars are split across persistent display messages so later events are not hidden by Discord's embed-size limit.

Rules and notes: Treat it as the public source for upcoming events. If event titles or times are wrong in Discord scheduled events, this display will mirror that.

## `event_map_requests.py`

Overview: Lets members request an immediate map change on the HLL public server through a staff approval workflow.

Slash commands: none.

Members can request a Public map or temporary Spectator access from the panel. Choose a variant and optionally a Sector 3 midpoint. The website offers the same options. Staff approve or deny each request.

For a midpoint request, the bot waits for players and checks the running variant. If needed it calls `set_map` once, waits 90 seconds and checks again. It then calls `set_game_layout` with the selected midpoint and four random sectors. The game can restart the match when applying the layout. Check the returned objectives before retrying a failed request.

A plain map approval changes the map immediately. Staff need Administrator, Manage Server or the configured map-admin role. Admin camera approval grants temporary Spectator access and schedules its removal.

## `contentfeed.py`

Overview: Pushes configured content automatically and allows manual override.

Slash commands: `/forcecontent`.

How to use: Let the scheduled feed run normally. Use `/forcecontent` only when staff need to publish immediately.

Rules and notes: Manual forcing is for exceptions, not normal posting. If overused, it defeats the point of having a feed schedule.

## `discordgreeting.py`

Overview: Handles welcome and greeting behavior for new arrivals.

Slash commands: none exposed here in the current bot loadout.

How to use: New members experience it automatically. Staff mainly maintain the channels and wording around it.

Rules and notes: Keep the greeting flow clear and short. If too much information lands at once, new members will miss the important bits.

## `trainee_alert.py`

Overview: Alerts the appropriate training team when a newly joined member receives the Infantry Trainee, Squad Leader Trainee, or Tank Crew Trainee role.

Slash commands: `/test_trainee_alert` with an Infantry, Squad Leader, or Tank Crew choice.

How to use: The bot posts automatically in the configured trainer channel and pings the trainee and matching trainer role. A matching trainer or member with Manage Server permission can use `/test_trainee_alert` to post a clearly labelled test alert using themselves as the trainee.

Rules and notes: Infantry continues to use the exact role names **Infantry Trainee** and **Infantry School Trainer**. Squad Leader Trainee uses role ID `1107595211862966283` and posts to the Infantry training channel without pinging a trainer role. Tank Crew uses configured Discord role IDs. The bot must be able to view and send messages in the configured channels and must have permission to mention the trainer roles used by the other alerts.

## `echo.py`

Overview: Lets approved users send a controlled message through the bot.

Slash commands: `/7drecho`.

How to use: Use `/7drecho` in the channel where you want the message posted.

Rules and notes: This is best for repeat notices, standardized announcements, or places where you want limited people to publish without wider permissions.

## `mapvote.py`

Overview: Runs the map voting workflow and persistent vote embed.

Slash commands: `/mapvote_enable`, `/mapvote_disable`.

Members vote in <#1583904480204693595>. Voting closes two minutes before match end.

Approving a Public map or midpoint request cancels the current ballot without applying its winner or the default rotation. Voting resumes with an empty ballot when CRCON reports the requested layer. For a midpoint or a reload of the same layer, the bot also waits for a new match start. A request waiting for players keeps voting paused. Denials and admin camera decisions leave voting alone. A staff disable stays in effect.

Staff can enable or disable voting. A winner goes first in the CRCON rotation. The bot checks the next map after 60 seconds. No votes or disabling voting restores the six-map default rotation.

## `HLLInfLeaderboard.py`

Overview: Shows infantry top scores.

Slash commands: `/hllhighs-inftopscores`, `/hllhighs-infscoreadmin`.

How to use: Use `/hllhighs-inftopscores` to view the all-time infantry highs. Staff can use `/hllhighs-infscoreadmin` to correct or remove bad entries.

Rules and notes: This is a read-first scoreboard for members. Staff admin tools should only be used when correcting bad entries or removing invalid scores.

## `HLLArmLeaderboard.py`

Overview: Shows armour crew top scores.

Slash commands: `/hllhighs-armtopscores`, `/hllhighs-armscoreadmin`.

How to use: Use `/hllhighs-armtopscores` to view the all-time armour highs. Staff can use `/hllhighs-armscoreadmin` to correct or remove bad entries.

Rules and notes: Same principle as the infantry board: members read, staff correct only when necessary.

## `gohamm.py`

Overview: Runs the Go Hamm feature and its related output.

Slash commands: none exposed here in the current bot loadout.

How to use: Use it in the established channel or workflow already built around that feature.

Rules and notes: This is one of the more server-specific cogs. Keep usage aligned with the community context it was built for.

## `GameMonCog.py`

Overview: Tracks game or server activity and drives related automated posts or state changes.

Slash commands: `/gamemon_test_hll`.

How to use: Members mostly interact with the feed or buttons it creates. Staff can use `/gamemon_test_hll` to post a test Hell Let Loose feed message and verify that the cog is working.

Rules and notes: Because this cog is automation-heavy, wrong channel config or wrong status assumptions can have visible side effects. Treat it like a live feed system.

## `multi_trainee_tracker.py`

Overview: Provides Infantry, Recon, and Armour trainee progress for the website.

Slash commands: none exposed here in the current bot loadout.

How to use: Open Personnel on the website and select a trainee tracker. Membership and qualifications are read from current Discord roles.

Rules and notes: This cog no longer posts embeds or HTML attachments to Discord, schedules posting jobs, or requires tracker channels. The old channels can be deleted. Website tables and HTML/Excel exports remain available.

## `rollcall.py`

Overview: Runs scheduled roll calls and lets staff force them manually.

Slash commands: `/forcerollcall`.

How to use: Use `/forcerollcall` when a roll call needs to run immediately or a scheduled run was missed.

Rules and notes: Manual forcing should be the exception. If you use it too often, members stop trusting the schedule.

## `frontline_web.py`

Overview: Serves the HLL Frontline website, its live dashboard APIs, and the
authenticated Registered Building Inspector reporting form. Dashboard data is
read from the existing Discord cogs, so Discord remains the source of truth.

Slash commands: none.

How to use: Start the bot normally, then open `http://127.0.0.1:7020` on the
host. In production, Cloudflare Tunnel publishes that service at `https://hllfrontline.com`.
The bind address and port can be overridden with `FRONTLINE_WEB_HOST` and
`FRONTLINE_WEB_PORT`. Set `APPPIN` to a random value of at least eight
characters in `.env`; changing it and restarting logs out every website user.
Logged-in members can open **Registered Building Inspectors**, describe an
infringement, and take or upload a picture. A successful submission posts the
description, login name, and image to Discord forum post `1550851736523112469`
and channel `1098333222540152944`.
Each report receives an `RBI-...` reference and appears under **My reports**.
The top-right **I am** search lets members select their Discord account by
nickname, username, or user ID. That selection lasts for the current website
login and supplies the member identity for map and admin-cam requests. It is
self-selected, not a verified Discord login; staff approval is still required.
Administrators can change its status from `/admin`. The **Server status** page
also exposes Public map and admin-cam requests through
the existing Discord staff approval workflow. The **Knowledge base** searches
the articles in `liberationapp/knowledge_base.json`; edit that JSON file to add
or maintain clan-authored procedures without changing Python or JavaScript.

Rules and notes: Building reports accept JPEG, PNG, GIF, WebP, or HEIC images
up to 8 MB and descriptions up to 1,500 characters. Each website session can
submit five reports per hour. Delivery is treated as all-or-nothing: if the
second Discord post fails, the first is deleted where possible so the member
can retry without leaving a partial report. The bot needs View Channel, Send
Messages, Embed Links, and Attach Files in both destination channels.

## `nameshame.py`

Overview: Handles the name-and-shame process and moderation-adjacent admin actions.

Slash commands: none exposed here in the current bot loadout.

How to use: Use it only in the designated channels and only for the moderation workflow it was designed for.

Rules and notes: This is not a casual member feature. Because it affects reputation and moderation records, keep usage controlled and consistent.

## `outofoffice.py`

Overview: Member-facing leave of absence system with scheduled role handling and optional automated replies.

Slash commands: `/loa`, `/loa-list`, `/loa_responseoff`, `/loa_responseon`, `/loa-delete`.

How to use: Use `/loa` to start the setup in DM. Use `/loa-list` to review saved entries, `/loa-delete` to remove one, `/loa_responseoff` to disable auto replies, and `/loa_responseon` to turn them back on.

Rules and notes: This cog has important nuance. Short LOAs are one-off, daily, or weekday-based absences that are 10 hours total or less. They still use the LOA role, but they do not post a confirmation in the LOA channel. Long LOAs are one continuous block longer than 10 hours and they do post a confirmation for SNCO review. Recurring LOAs must stay at 10 hours or less. Automated LOA replies only begin once you have been offline for 6 hours. Staff can still manually add or remove the LOA role, so the role itself can exist without a saved automated schedule.

## `wardiary.py`

### Monthly Desert Rat poster

Run `/diaryboard month:Dec 2026` in any 7DR channel where you want the poster to appear. All three pages are included by default. Set `page2:False` to omit HLL Records or `page3:False` to omit Specialist Awards. Set both to False to post only the War Diary page. Choose a recorded month from the suggestions or type a month and year. Each run posts a new public copy in that channel. The current month is labelled in progress. Manual copies leave scheduled delivery unchanged. The bot needs View Channel, Send Messages and Attach Files.

At 09:00 UK time on the first day of each month, the bot posts the previous calendar month's results in [the results channel](https://discord.com/channels/1097913605082579024/1097984095411253279), starting with December 2026 on 1 January 2027. It checks again on startup and daily if the post failed or no player stats were available. Keep the scheduled delivery records in `wardiary_state.json` when migrating the bot to avoid duplicate posts.

Page one counts competitive and friendly matches by the date played in the War Diary. Each section ranks five distinct 7DR players by kills, deaths, combat, support, matches played, kills per minute or best single-game kills. KPM uses total kills divided by total minutes played and requires three matches in that month. Ties go in service name order. An asterisk marks a partial score. A dash marks an unfilled place.

Page two uses the last successful HLL Records snapshot inside the chosen month. It shows the five best H-Scores, infantry Kill ELOs, global infantry ranks and estimated win impacts, plus the five largest positive gains in Kill ELO and places. Players without an H-Score receive no impact award for the API's default contribution. Months without ratings show dashes. A failure to render page two still allows page one to be sent.

Page three ranks the top five positive totals for satchel kills, grenade kills and two vehicle destruction awards across the same matches as page one. Vehicle awards use linked T17 IDs and current Discord roles, including on historical reruns. Tank Hunter requires 22nd (1099031811692183564) and Tank Buster requires 1/5th (1259814883248177196). Dual-role members qualify for both. Weapon awards use recorded kills with the named weapons. Missing data is never inferred from other scores. An asterisk marks incomplete coverage.

Deploy `diary_board.py`, `hll_ratings.py`, the dashboard assets including `ratings.js` and the five files `data/Vintage Rat Radio Poster1.png`, `data/Page 2 Global Rankings.png`, `data/Page 3 Specialist awards leaderboard poster.png`, `data/BarlowCondensed-Bold.ttf` and `data/Bangers-Regular.ttf` alongside the cog. The bot checks `BOT_DATA_DIR` first and falls back to the repository's `data` directory.

### HLL Records ratings

Global Ratings covers the main guild's Basic Trained members with a linked T17 player ID. The bot sends only the game IDs in groups of up to 100 to `https://hllrecords.com/api/balance`, using the unassigned team and neutral Warfare defaults. It never queries Vietnam. The 7DR rank orders H-Scores within the clan. Global rank refers to infantry Kill ELO. The website and Discord commands read local snapshots, so opening a profile does not make an external request.

The bot refreshes ratings once a day at 23:50 UK time. Up to ten groups of 100 players fit in one request. If the bot starts after 23:50, it can still collect that day's ratings before UK midnight. It records the attempt before sending, so a failure or restart cannot trigger another refresh that day. A failure preserves the last successful snapshot. If the Global Ratings tab reports HTTP 403, check the host's access with HLL Records. The bot cannot reconstruct historical ratings from match stats. Back up `hll_ratings.db` under the bot's data directory when migrating.

Monthly gains compare against the previous month's final calendar day or the first available value in the selected month. Two readings on distinct dates are required. Moving from rank 200 to rank 150 gains 50 places. The separate 14-day change comes from HLL Records. Select a name in Global Ratings or open Player Progression to inspect a player or clan average over time. Unavailable values are excluded from averages. Use the **My Performance** button in <#1586760356104114176> for a private summary of your own ratings and 7DR rank.

### Match imports and corrections

The All-time leaderboard tab on the website and `/wardiary_leaderboard [page]` show the 7DR kills leaderboard. The website shows raw kills, deaths, match counts, K/D, KPM, cumulative scores and weapon rankings from completed CRCON and Bifrost match exports. Players are grouped by their stable game player ID and included when a linked match identifies them with a 7DR tag or their T17 ID is in the main Discord server's stored `Basic Trained` mapping. Updated mappings apply to previously imported matches. Players who qualify through both their role and tag count once. An untagged, unmapped player is omitted until their ID can be identified. The importer checks every five minutes, refreshes CRCON results daily and retries failures after 15 minutes. Use a link to a specific match. Generic server pages cannot supply an export. Missing, unsupported, duplicated, failed, and stale links are counted visibly. A link assigned to multiple entries is excluded until corrected. Replacing a link or deleting an entry removes its old contribution immediately; replacement stats appear after import. The archive lives in `data/wardiary_stats_state.json` (or under `BOT_DATA_DIR`).

For Bifrost matches, paste the match URL with or without `/crcon`. The bot checks existing diary entries on startup, imports completed matches once and uses the saved player totals even after the original site goes offline. Back up `wardiary_state.json`, `wardiary_stats_state.json` and `clan_t17_map.json` together to preserve diary entries, player totals and clan identification.

Use `/wardiary_edit` inside a result thread, or provide its forum-post link or thread ID as `entry`. Supply only the fields to correct: `opponent`, `match_date` (DD/MM/YY), `map_name`, `midpoint`, `result` (7DR score first), `match_type`, `played_as`, or `stats_link`. Set `clear_stats_link: true` to remove a link. Example: `/wardiary_edit entry:<post link> result:2-3 played_as:Axis`. Administrators, members with Manage Server, or members with a configured War Diary role can edit. Corrections update the saved entry, result-post text, image, title, map tag, faction sides, and exports while preserving the original submitter. A linked review thread is renamed to match the correction. The bot needs Manage Threads and access to edit its original result message. Archived or locked result threads are temporarily opened and restored after editing.

Overview: Keeps a cleaner record of wars, events, or match history.

7DR administrators can use `/refreshratings` to take the day's snapshot early. The private reply reports the result. An API attempt uses the same daily allowance as the 23:50 job, even if the request fails. Run `/diaryboard` again to post a new copy with the saved ratings.

Slash commands: `/diaryboard`, `/refreshratings`, `/wardiary_leaderboard`, `/wardiary_edit`, `/wardiary_export`, `/transcript`.

How to use: Use the submission button in the War Diary forum to record results. Select the map and its midpoint, then choose the combined match type and result. Choose `Other / not listed` to type a midpoint that is not in the catalogue. Finally select **Played as**: Axis, Allies, British, or Canadians; this opens the date and optional stats-link form. Each successful submission also opens `Event Review 7DR Vs OPPONENT MAP DD/MM/YY` in the event review channel. Run `/transcript` inside one of those threads to privately download its full discussion as a text file. Members with a configured War Diary role can run `/wardiary_export` to download a CSV containing the match date, map, midpoint, clans played, result, played-as faction, Allied clan, Axis clan, and stats link. Downloads are only shown to the person who ran the command.

Rules and notes: Event review threads are created in channel `1116768642017796146`; the bot needs View Channel, Send Messages, Create Public Threads, Send Messages in Threads, and Read Message History there. `/transcript` only works within threads belonging to that channel. British and Canadians are recorded on the Allied side while preserving the exact **Played as** choice. Older saved matches are backfilled from their forum posts during export. Retired `7dr-stats.hlladmin.com` links are rewritten to `7drstats.hllfrontline.com`. Replace retired match links with the corresponding CRCON game URL. For a public CRCON `/games/{id}` link, the exporter inspects the corresponding match API and compares its Allied/Axis score with the recorded War Diary result. Clan-tagged player names are used as a fallback. A missing link, inaccessible match, unsupported stats provider, or inconclusive result leaves the side cells blank rather than guessing.

## My Performance

The bot maintains one **My Performance** message in <#1586760356104114176> on startup and when the T17 index updates. All channel readers can see the shared website PIN from `APPPIN` and the Basic Trained members missing a T17 link. Restrict channel visibility to the intended audience. The bot needs View Channel, Send Messages and Embed Links in both the panel and review channels.

Members can check their own status privately, submit a 32-character hexadecimal HLL player ID or paste their HLL Records profile link. The request goes to <#1239548993751482438>. A different member with the T17 admin role must verify ownership before approving. Approval updates the same shared mapping as `/t17_overwrite`, including the Basic Trained VIP and roster refresh. Rejection leaves existing links intact. Members can check the result with **My T17 status** if DMs are closed. Preserve `my_progress_state.json` in the bot data directory across restarts.

Open [My Performance](https://hllfrontline.com/?view=my-performance) and use **I am…** to choose a Discord member. The choice lasts for that login and lets anyone with dashboard access view that player's stats. It does not verify ownership or change the Discord link. War Diary matches and rating history use the linked ID. Verified high scores use Discord membership, including exact armour crew membership, so they can appear even without a T17 link. The calendar month filter applies to War Diary results. Ratings and verified records cover all available history. Select 7DR rank in Rating history to see your daily position by H-Score. Tied players share a position.

## `t17_role_index.py`

RatBot gives every Basic Trained member with a unique T17 ID permanent VIP on
Public. It manages existing VIPs too. Leaving Discord or losing the role removes
that permanent VIP. The bot checks at startup, after role and T17 changes, and
every 15 minutes. Staff can correct missing or duplicated IDs with
`/t17_overwrite`. Check the sync messages in <#1239548993751482438>.

## `t17lookup.py`

Overview: Fixes or stores shared T17 IDs for members.

Slash commands: `/t17_overwrite`.

How to use: Staff use `/t17_overwrite` when automatic matching is wrong, missing, or inconsistent across systems.

Rules and notes: This is a correction tool. Use it when data matching fails, not as the first option for every member.

## `t17serveradmin.py`

Overview: Grants temporary CRCON Spectator/admin-cam access using a member's shared T17 ID and automatically removes it when the selected duration expires.

Slash commands: `/t17admincam`, `/hll_backend_status`.

How to use: Run `/t17admincam`, select the Discord member, choose Public, and enter a duration from 1 to 168 hours.

Only Public is available. Existing game admin roles are preserved. Temporary Spectator grants and scheduled removals are tracked across restarts.

## `applyroletomessage.py`

Overview: Applies one role to everyone who reacted to one specific message with one specific emoji.

Slash commands: `/applyroletomessage`.

How to use: Use `/applyroletomessage` with the message link, the exact emoji, and the role to assign.

Rules and notes: This is an admin/staff tool, not a self-serve reaction-role system. The bot needs `Manage Roles`, and its top role must be above the target role. Use the exact message link and exact emoji or it will not match the intended reaction set.

## `reaction_roles.py`

Overview: Provides one persistent directory for HLL rank roles, infantry play style, community teams, and birthday management.

Slash commands: none.

How to use: In the role directory channel, choose one HLL rank and/or one play style. Members can also join or leave the Registered Building Inspector team, which checks building-code compliance in HLL. Use the birthday menu to add or update a birthday through the `DD MM YYYY` form, remove it, or view the current month's birthdays. Submit `DD MM` without a year to keep the birth year and age private.

Rules and notes: Existing roles and birthday records are preserved. A role category changes only when that member uses its menu. Each role category is exclusive, so choosing a new option replaces any other configured role in that category. Birthday announcements and monthly summaries continue in the birthday channel. The bot needs `Manage Roles`, and its top role must be above every role managed by the selector.

## `raid.py`

Overview: Creates raid calls and manages immediate or scheduled 7DR server seeding.

Slash commands: `/raideveryone on`, `/raideveryone off`.

How to use: Use **Initiate Raid** for another clan server. Use **Seed 7DR**, then choose **Seed Now** for an immediate live post or **Schedule Seed** to enter a UK start time. Scheduled posts let members choose **I'm Interested**, **AFK Possible**, or **Withdraw**, and automatically become live seed posts at the selected time.

Rules and notes: Scheduled times accept `19:30`, `today 19:30`, `tomorrow 19:30`, or a full date such as `27/07/2026 19:30`, all interpreted in the Europe/London timezone. A time without a date means the next occurrence of that time. The two interest choices are mutually exclusive, schedules persist across restarts, must be within seven days, and carry both definite and AFK-possible members into the live signup. At the scheduled time the interest post is replaced by the normal raid embed with a raid GIF and the configured `@everyone` mention; no separate start message is posted. Members with any of Comp Fixer, Scrim Fixer, Map Maker, Squad Maker, Training Fixer, or 7DR-SNCO can initiate raids, initiate or schedule seeding, and change raid pings.

## `strategic_review_note.py`

Overview: Creates transcript-backed strategic review threads and posts a weekly index of every tracked note.

Slash commands: `/strategic-review-note`.

How to use: Run `/strategic-review-note`, enter a title, and supply the transcript start in UK time. Accepted examples are `09:30`, `today 09:30`, `yesterday 18:00`, `07/08/2026 09:30`, and `2026-08-07 09:30`. In the parent channel the bot posts the `.txt` transcript beneath a bold `Strategic Review Note: <your title>` heading and opens the thread from that post. Inside the thread it posts the detailed status embed and close control. Paste the transcript into ChatGPT for a summary and continue the discussion in the thread.

Rules and notes: Members with any of **Comp Fixer**, **Scrim Fixer**, **Map Maker**, **Squad Maker**, or **Training Fixer** can run the slash command. The transcript ends at the instant the command is run. Anyone who can use the header can press **Close Note**, which archives and locks its thread. Deleting either the thread or its transcript/header message removes that note from the saved index and future Monday summaries. Every Monday at 09:00 UK time the bot posts an embed index with open and closed counts and links to all tracked notes. The bot needs View Channel, Read Message History, Send Messages, Attach Files, Create Public Threads, Send Messages in Threads, and Manage Threads in the configured channel.

# Officer information panel

The officer panel replaces the standalone NameShame panel. The same message
contains the strike list, report-details dropdown, **Report Player** and
**Admin Reports** buttons alongside the officer resources and PDF browser.
Approvals and admin strike changes refresh this combined panel. After successful
publication, the bot removes its saved legacy reporting message; a deletion
failure is logged and can be resolved by manually deleting that old message.
Keep `cogs.nameshame` loaded: it supplies the reporting backend and continues
using `nameshame_state.json`, existing role restrictions and approval channel.
It no longer posts a separate panel.

`cogs.officer_info` creates or updates its panel in channel `1549529105874165911`
when the bot becomes ready. Administrators can also run `/officer-info` to refresh
the same message. Channel permissions determine who can see the panel and PIN;
use the officer channel's existing access restrictions.

Set `OFFICER_WEBSITE_PIN` in the deployment environment or `.env`. Install the
updated `requirements.txt` and deploy `data/7DR NCO and Admin Guide (1).pdf`
(under `BOT_DATA_DIR` if configured). The guide uses pypdfium2 to display original
PDF pages with private Previous/Next controls. Readers expire after ten minutes
of inactivity and can be reopened from the persistent panel.

The website and T17 member index appear as text links in the panel. The index
shows the raw HTML attachment URL from the current message recorded in
`t17_role_index_state.json`. Every index upload triggers an officer panel refresh,
including when a deleted index message is recreated. Use `/officer-info` to fetch a new
URL if the attachment link expires. The bot needs View Channel, Read Message History, Send Messages,
Embed Links and Attach Files. Keep `officer_info_state.json` in the data directory
to reuse the panel across restarts.

## In-game broadcast kill feed

`cogs.broadcast_killfeed` displays recent CRCON kills in the server broadcast
banner, for example `SoldierOne [M1 GARAND] EnemyPlayer`. Team kills have a
`[TK]` prefix. This uses the game's existing banner; its position, font, and
colour are controlled by HLL, so it cannot reproduce Call of Duty's HUD exactly.

Administrators and members with the server admin role can use:

- `/killfeed action:on server:Public`
- `/killfeed action:status server:Public`
- `/killfeed action:test server:Public` to send a sample kill/TK banner immediately
- `/killfeed action:off server:Public` to stop updates and clear the banner
- `/killfeed action:on server:Public award_kills:50`
  to congratulate the first player to 50 enemy kills each match and give them
  three months of VIP on that game server
- `/killfeed action:on server:Public challenge:all` to enable all five mini challenges
- `/killfeed action:rules_test server:Public` to send the configured challenge
  rules through `message_all_players` immediately, without awarding VIP
- `/killfeed action:on server:Public awards:false` to disable awards

Mini challenges default to three calendar months of VIP for the first eligible
winner of each challenge, with a maximum of one prize per player per match:

| Slash-command challenge | Default win condition |
| --- | --- |
| `first_blood` | First enemy kill of the match |
| `kill_streak` | 7 enemy kills without dying |
| `quick_double` | 2 enemy kills within 5 seconds |
| `sidearm` | 3 pistol kills |
| `melee` | First enemy melee kill |

`challenge:all` adds these five to any existing kill-target award; it preserves
existing targets and prizes. On loading saved settings, the old five-kill streak
default becomes seven, and weapon specialist is removed. Other custom streak
targets and prize durations are retained.
Players who have already won a prize cannot claim another challenge that match;
unclaimed challenges remain open to other players. If one kill completes multiple
challenges, priority is first blood, kill target, streak, quick double, sidearm,
then melee. Team kills and suicides earn no progress.
Deaths (including being team-killed or suicide) reset kill streaks. Sidearm
recognition uses the supported pistol names in the logs; melee recognition uses
knife, shovel, spade, Feldspaten and machete names.

To adjust one challenge without replacing the others:

- `/killfeed action:on challenge:kill_streak award_kills:8 vip_months:1`
- `/killfeed action:on challenge:sidearm award_kills:3 vip_months:3`
- `/killfeed action:on challenge:all vip_months:3`

Targets range from 1 to 10,000, and `vip_months` from 1 to 12. First blood and
melee always require one kill; quick double always requires two in five seconds.
Omitting `challenge` while setting `award_kills` updates the original total-kill
target, preserving any configured mini challenges.

At a new match start, the welcome remains in the normal kill-feed banner, and
the active challenges and VIP prizes are also sent via `message_all_players`.
CRCON sends these messages separately from the broadcast
overlay. Each challenge is sent on its own line in `Challenge - Win condition`
format, for example `Kill Target - First to 35 enemy kills`, using the configured
target. Each message starts with `Reward is X months VIP, enemy kills only, first to reach!`,
using the configured reward duration. Challenges with different durations get
separate messages. Actual newline characters separate the lines. The rules are split
into messages of at most 200 characters, sent at least six seconds apart. Rules
messages expire after two minutes or at the next match start, so old rules do
not keep appearing later in the match. Failed or unacknowledged deliveries
are retried within that window. `status` shows rules messages waiting, the last
accepted rules message, and any delivery errors. `rules_test` uses the same
delivery path and works without waiting for a new match. A lost API response
can cause a repeated message on retry. A true acknowledgement clears that message.

Award settings are optional and saved separately for each server. Omitting them
keeps the current settings. Set `award_kills` (1 to 10,000) to choose the target;
no custom award message is needed.
`status` shows the configured challenges. Configure them before the next match starts;
team kills do not count, and only the first player to reach the target wins.
The feed announces the winner in a separate banner before the next kill page:
`PlayerName, congrats on reaching 50 kills`.
Mini-challenge winners get `PlayerName, congrats on winning ChallengeName!`.
The feed also grants the configured VIP duration (three calendar months by
default) through CRCON, using the winner's
platform ID from the kill log. The expiry is calculated from the winning kill;
CRCON receives the exact UTC deadline. Existing VIP
that lasts longer (or has no expiry) is preserved. This covers the server where
the player won. Rewards require a platform ID; names alone are never used to
guess an account. The congratulations banner does not confirm VIP succeeded.

Earned VIP rewards are saved in `data/broadcast_killfeed_vip_awards.json` (under
`BOT_DATA_DIR` when configured), retried after API failures, and resumed after
restarts, even if the feed has since been disabled. Keep this file when deploying.
Retries retain the original expiry and check existing VIP before granting, to
avoid extending it again after a lost response. `status` shows pending rewards,
the last processed winner, and VIP errors separately from broadcast errors.
The reward ledger also enforces the one-prize-per-player limit after restarts.

Automated checks on Ubuntu (these simulate CRCON and grant no real VIP):

```bash
./.venv/bin/python -m pytest tests/test_broadcast_killfeed.py tests/test_killfeed_vip_rewards.py tests/test_killfeed_challenges.py -q
```

The server choice defaults to Public. Both servers start disabled. Settings
persist in `data/broadcast_killfeed.json` (under `BOT_DATA_DIR` when configured).
The cog loads with the bot; restart after deploying to register the command.
It uses the configured CRCON panel URL and API key.

If no banner appears, use `test` on the same server you are playing on. This
sends a sample directly and reports whether CRCON accepted it, without
waiting for a real kill. It does not enable the feed. An enabled feed keeps the
test for up to 45 seconds, or advances to queued kills after 10 seconds. If the feed is
disabled, use `off` with the same server to clear the test. `status` reports
the last successful log poll, returned log count, recognised and recent kill
counts, newest log timestamp, queued kill count, kills sent in pages since startup,
last accepted broadcast, and any last error. It also reports whether polling and
display schedulers are running, active workers, the last log-request attempt,
and remaining cooldown times. Status responds without waiting for a network
worker's server lock and restarts stopped schedulers when the cog is loaded.
Acceptance by CRCON
does not confirm that the banner rendered on a player's screen.

The feed reads structured events from `get_recent_logs` every 16 seconds.
Recognised kills are queued
in arrival order, oldest first within each returned batch. The banner shows up to
five kills per page within 500 characters. While kills are waiting, pages advance
every 10 seconds independently of log polling. The final page stays for 45 seconds
after being sent and is then cleared. A burst of 12 kills appears as pages of
five, five, and two; excess kills are not discarded at the five-line limit.
When a match-start log arrives, the feed clears the previous match's queued
kills, displayed page, and award progress. Its first banner is
`Welcome to 7DR! this is our kill feed, join us at discord.gg/7DR`.
New-match kills wait behind this welcome banner and advance after 10 seconds.
Delayed logs from before that match start are ignored. Enabling the feed or
restarting the bot establishes a baseline without replaying old banners or
awards. Award tracking requires a match-start marker in the logs; if the current
match's start is unavailable, tracking begins with the next observed match.
Pages leave the queue only when CRCON accepts the broadcast. Failed sends retain
the waiting kills for retry. Rate-limit delays are read from structured errors or
the endpoint's plain-text "Please wait N seconds" response; the local scheduler
checks once a second and retries after the stated delay. Unknown API failures
use a 60-second backoff. Log and broadcast cooldowns are separate, so a raw-log
limit does not pause already queued pages, and a broadcast limit does not stop
log polling. Status retains each source's error until that source succeeds.
Outages can delay expiry and updates.
The Public worker has a 45-second timeout including lock
waits, record a visible error on timeout, and retain queued kills for retry.
A watchdog checks every 10 seconds and restarts stopped poll/display schedulers
without clearing their queues. If CRCON rejects the API key, check the bot
account and key before restarting the service.
Newly received kills up to two minutes old are accepted to tolerate CRCON log
delivery delay; older incoming events are discarded. Accepted kills do not expire
while waiting in the queue. Repeated events do not extend display time or join the
queue again. Queue capacity is not capped: sustained arrivals above five kills
per 10 seconds build a backlog, visible in `status`. Queue contents are in memory;
restarting, unloading, or turning the feed off discards pending pages. Startup and
re-enabling skip existing logs.

While enabled, the feed takes over the existing broadcast banner. Disable the
broadcast rotation in CRCON to prevent it
overwriting the feed. Turning the feed off clears it; it does not restore a
previous announcement. Disable the feed with the command before unloading the
cog or stopping the bot if you want its last banner cleared.

The bot uses `set_broadcast` for the banner and `message_all_players` for rules.

## Map spin

Use the permanent panel in <#1587549283299627038>. Choose **Set team names**
to change 7DR and Opponent. The first person to use a control reserves the
panel until they press **Reset**, complete a draw or leave it idle for ten
minutes. The destination defaults to the panel channel. Setup details
are visible to everyone in that channel.

The bot refreshes the same panel on startup and replaces it if deleted.
Keep `mapspin_state.json` in the bot data directory. The bot needs Read
Message History in the panel channel.

Run `/mapspin opponent:RMC` to open a private setup for 7DR vs RMC. Both names
are optional. Use `team` to change 7DR. The default opponent is labelled Opponent.

- **TAF pool** uses the 14 league maps. **Custom pool** lets you tick any of the
  20 TAF daytime maps, including Stalingrad, Driel, Remagen, Smolensk, Tobruk and El Alamein.
- Untick **Midpoint**, **Sides** or **Server host** to leave them out independently.
- The target defaults to the current channel or thread. Change it in the channel
  picker before pressing **Spin**. You and the bot need permission to view the
  destination, send messages, embed links and attach files there.
- The animation slows down and finishes on a result card. A single fixed map
  with midpoint off goes straight to the card. Each draw is independent.

Deploy `data/taf_maps`, `data/Bangers-Regular.ttf` and `data/BarlowCondensed-Bold.ttf`
under the bot data directory. The daytime images come from the
[TAF map source](https://github.com/MarechJ/hll_rcon_tool/tree/master/assets/hll/images/maps).
