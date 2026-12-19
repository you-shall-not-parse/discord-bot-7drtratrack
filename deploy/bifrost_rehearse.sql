BEGIN;
SET LOCAL TIME ZONE 'UTC';
SET LOCAL statement_timeout = '5min';
SET LOCAL search_path = pg_temp, public;
DO $$
BEGIN
  IF current_database() !~ '^bf_rehearsal_[0-9]{8}_[0-9]{6}_[a-f0-9]{8}$'
     OR (SELECT version_num FROM public.alembic_version) IS DISTINCT FROM 'b7d9e2a641c0'
     OR NOT EXISTS (SELECT FROM public.map_history WHERE id=2771 AND server_number=1
                    AND map_name='stmereeglise_warfare_night') THEN
    RAISE EXCEPTION 'Wrong rehearsal database, schema or snapshot';
  END IF;
END $$;
CREATE TEMP TABLE bf_maps (
 mid uuid PRIMARY KEY, source_id uuid, started timestamptz, ended timestamptz,
 layer text, participants int, reason text, allied int, axis int, duration int,
 UNIQUE(started, ended, layer)
);
CREATE TEMP TABLE bf_stats (
 mid uuid REFERENCES bf_maps, pid text, pname text, kills int, deaths int, tk int,
 played int, kpm float, dpm float, kd float, combat int, offense int, defense int,
 support int, lvl int, vk int, destroyed int, ks int, ds int, bytk int, longest int,
 shortest int, weapons json, by_weapon json, victims json, attackers json,
 PRIMARY KEY(mid,pid)
);
-- COPY bf_maps
-- COPY bf_stats
CREATE TEMP TABLE baseline AS SELECT id, to_jsonb(m) AS original FROM public.map_history m;
CREATE TEMP TABLE totals AS SELECT count(*) AS n FROM public.player_stats;
DO $$
BEGIN
 IF (SELECT count(*) FROM bf_maps) <> 523 OR (SELECT count(*) FROM bf_stats) <> 15367
    OR (SELECT count(DISTINCT pid) FROM bf_stats) <> 5215
    OR EXISTS (SELECT FROM bf_maps b JOIN public.map_history m
       ON m.server_number=1 AND m.start < b.ended AND coalesce(m."end",'infinity') > b.started)
 THEN RAISE EXCEPTION 'Bad input counts or overlap with existing history'; END IF;
END $$;
CREATE TEMP TABLE profiles AS
 SELECT DISTINCT ON (pid) pid,pname,lvl,ended,min(started) OVER (PARTITION BY pid) AS first_seen
 FROM bf_stats JOIN bf_maps USING(mid) ORDER BY pid, ended DESC, mid;
INSERT INTO public.steam_id_64(steam_id_64,created)
 SELECT pid,first_seen FROM profiles ON CONFLICT (steam_id_64) DO NOTHING;
INSERT INTO public.player_soldier(playersteamid_id,name,level,updated)
 SELECT s.id,pname,lvl,ended FROM profiles p JOIN public.steam_id_64 s ON s.steam_id_64=p.pid
 ON CONFLICT (playersteamid_id) DO NOTHING;
INSERT INTO public.player_account(playersteamid_id,is_member,lang,updated)
 SELECT s.id,false,'en',ended FROM profiles p JOIN public.steam_id_64 s ON s.steam_id_64=p.pid
 ON CONFLICT (playersteamid_id) DO NOTHING;
-- Keep Bifrost UUIDs and source servers independent of CRCON's single public server.
CREATE SCHEMA bifrost_7dr;
CREATE TABLE bifrost_7dr.match_source AS
 SELECT mid,source_id,reason,participants,started,ended,layer,
 nextval(pg_get_serial_sequence('public.map_history','id'))::integer AS map_id
 FROM bf_maps ORDER BY started,mid;
ALTER TABLE bifrost_7dr.match_source ADD PRIMARY KEY(mid), ADD UNIQUE(map_id);
INSERT INTO public.map_history(id,creation_time,start,"end",server_number,map_name,
 result,game_layout,cap_flips,match_time,game,morale_history)
 SELECT x.map_id,b.started,b.started,b.ended,1,b.layer,
 json_build_object('Axis',axis,'Allied',allied),'{"requested":[],"set":[]}',
 '[]',duration,1,'[]' FROM bf_maps b JOIN bifrost_7dr.match_source x USING(mid);
-- Unavailable streaks, vote counters, combined counters and unit history use empty defaults.
INSERT INTO public.player_stats(playersteamid_id,map_id,name,kills,deaths,teamkills,
 time_seconds,kills_per_minute,deaths_per_minute,kill_death_ratio,combat,offense,
 defense,support,level,vehicle_kills,vehicles_destroyed,kills_streak,
 deaths_without_kill_streak,deaths_by_tk,longest_life_secs,shortest_life_secs,
 weapons,death_by_weapons,most_killed,death_by,teamkills_streak,deaths_by_tk_streak,
 nb_vote_started,nb_voted_yes,nb_voted_no,kills_and_assists,deaths_and_redeploys,units)
 SELECT s.id,x.map_id,b.pname,b.kills,b.deaths,b.tk,b.played,b.kpm,b.dpm,b.kd,
 b.combat,b.offense,b.defense,b.support,b.lvl,b.vk,b.destroyed,b.ks,b.ds,b.bytk,
 b.longest,b.shortest,b.weapons,b.by_weapon,b.victims,b.attackers,0,0,0,0,0,0,0,'[]'
 FROM bf_stats b JOIN bifrost_7dr.match_source x USING(mid)
 JOIN public.steam_id_64 s ON s.steam_id_64=b.pid;
DO $$
BEGIN
 IF EXISTS (SELECT FROM baseline b LEFT JOIN public.map_history m USING(id)
            WHERE b.original IS DISTINCT FROM to_jsonb(m))
 OR (SELECT count(*) FROM public.map_history) <> (SELECT count(*)+523 FROM baseline)
 OR (SELECT count(*) FROM public.player_stats) <> (SELECT n+15367 FROM totals)
 OR EXISTS (SELECT FROM bf_stats b JOIN bifrost_7dr.match_source x USING(mid)
   LEFT JOIN public.steam_id_64 s ON s.steam_id_64=b.pid
   LEFT JOIN public.player_stats p ON p.playersteamid_id=s.id AND p.map_id=x.map_id
   LEFT JOIN public.player_account a ON a.playersteamid_id=s.id
   LEFT JOIN public.player_soldier t ON t.playersteamid_id=s.id
   WHERE p.id IS NULL OR a.id IS NULL OR t.id IS NULL OR
   (p.kills,p.deaths,p.teamkills,p.time_seconds,p.name) IS DISTINCT FROM
   (b.kills,b.deaths,b.tk,b.played,b.pname))
 THEN RAISE EXCEPTION 'Rehearsal verification failed'; END IF;
END $$;
SELECT current_database(),count(DISTINCT map_id) AS imported_games,count(*) AS stats,
 sum(kills) AS kills,sum(deaths) AS deaths FROM public.player_stats
 JOIN bifrost_7dr.match_source USING(map_id);
SELECT count(*) AS total_games, max(id) AS highest_id FROM public.map_history;
SELECT id,start,map_name FROM public.map_history ORDER BY start DESC LIMIT 5;
COMMIT;
