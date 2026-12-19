"""Build only from the exact zipapp that was rehearsed on traintrackerserv."""
import hashlib
from pathlib import Path
import sys
from zipfile import ZipFile, ZIP_DEFLATED

EXPECTED = "17de5e9fc1e22e1dd0e04266740f272e0947179f2d6c54f3c75d49462bf75385"
HERE = Path(__file__).resolve().parent


def live_sql(source):
    if hashlib.sha256(source.read_bytes()).hexdigest() != EXPECTED:
        raise ValueError("Expected the verified v2 rehearsal package")
    with ZipFile(source) as archive:
        sql = archive.read("rehearse.sql").decode()
    guard = "current_database() !~ '^bf_rehearsal_[0-9]{8}_[0-9]{6}_[a-f0-9]{8}$'"
    if sql.count(guard) != 1:
        raise ValueError("Missing database guard")
    sql = sql.replace(guard, """current_database() <> 'rcon'
     OR to_regnamespace('bifrost_7dr') IS NOT NULL
     OR (SELECT count(*) FROM public.map_history) < 2771""")
    sql = sql.replace("CREATE TEMP TABLE baseline AS", """SET LOCAL lock_timeout = '5s';
LOCK TABLE public.map_history, public.player_stats IN SHARE ROW EXCLUSIVE MODE;
CREATE TEMP TABLE baseline AS""")
    return sql.replace("Rehearsal verification failed", "Live verification failed").replace(
        "COMMIT;", """DO $$
BEGIN
 IF (SELECT count(*) FROM bifrost_7dr.match_source) <> 523
 OR NOT EXISTS (SELECT FROM public.player_stats JOIN bifrost_7dr.match_source USING(map_id)
                HAVING count(*)=15367 AND sum(kills)=117912 AND sum(deaths)=121891)
 THEN RAISE EXCEPTION 'Unexpected live import totals'; END IF;
END $$;
COMMIT;""")


if __name__ == "__main__":
    source = Path(sys.argv[1])
    sql = live_sql(source)
    target = source.with_name("7DR-HLL-523.live.pyz")
    with ZipFile(target, "x", compression=ZIP_DEFLATED) as z:
        z.write(HERE / "bifrost_live.py", "__main__.py")
        z.write(HERE / "bifrost_rehearse.py", "bifrost_rehearse.py")
        z.writestr("live.sql", sql)
    print(target, hashlib.sha256(target.read_bytes()).hexdigest())
