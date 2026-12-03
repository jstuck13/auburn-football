"""Pull CollegeFootballData (CFBD) into auburn.db.

    python fetch.py              # current season
    python fetch.py 2024 2025    # specific seasons
    python fetch.py --daily      # only the open transfer portal + Auburn's commits (2 calls)
    python fetch.py --bootstrap  # empty database -> last 3 seasons + older recruiting classes (~110 calls)
    python fetch.py --test       # offline self-check, no API calls

Every run replaces the season's rows, so re-running is safe.
Roughly 30 API calls per season (free tier = 1000/month).
"""
import csv, datetime, json, os, sqlite3, sys, urllib.parse, urllib.request
from pathlib import Path

HERE = Path(__file__).parent
DB = HERE / "auburn.db"
TEAM = "Auburn"
API = "https://api.collegefootballdata.com"
remaining = "?"


def get(path, **q):
    global remaining
    # GitHub Actions passes the key as a secret (env var); locally it lives in cfbd_key.txt
    key = (os.environ.get("CFBD_KEY") or (HERE / "cfbd_key.txt").read_text()).strip()
    url = f"{API}{path}?{urllib.parse.urlencode(q)}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        remaining = r.headers.get("X-CallLimit-Remaining", remaining)
        return json.load(r)


def flat(d, pre=""):
    """{'clock': {'minutes': 3}} -> {'clock_minutes': 3}; lists become JSON text."""
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(flat(v, f"{pre}{k}_"))
        else:
            out[pre + k] = json.dumps(v) if isinstance(v, list) else v
    return out


def save(db, table, rows, season=None):
    """Replace `season`'s rows in `table` (all rows if season is None). Columns grow to fit the data."""
    rows = [flat(r) | ({"season": season} if season is not None else {}) for r in rows]
    cols = sorted({k for r in rows for k in r})
    db.execute(f'CREATE TABLE IF NOT EXISTS "{table}" (season INTEGER)')
    have = {c[1] for c in db.execute(f'PRAGMA table_info("{table}")')}
    for c in cols:
        if c not in have:
            db.execute(f'ALTER TABLE "{table}" ADD COLUMN "{c}"')
    if season is None:
        db.execute(f'DELETE FROM "{table}"')
    else:
        db.execute(f'DELETE FROM "{table}" WHERE season = ?', (season,))
    if rows:
        db.executemany(
            f'INSERT INTO "{table}" ({",".join(f"{chr(34)}{c}{chr(34)}" for c in cols)}) VALUES ({",".join("?" * len(cols))})',
            [tuple(r.get(c) for c in cols) for r in rows],
        )
    stamp(db, table if season is None else f"{table}:{season}")
    db.commit()
    print(f"  {table:<16} {len(rows):>7} rows")


# any CFBD position code (roster, recruit, portal) -> the page's position group
GROUP = {"QB": "QB", "PRO": "QB", "DUAL": "QB", "RB": "RB", "FB": "RB", "APB": "RB", "WR": "WR", "TE": "TE",
         "OL": "OL", "OT": "OL", "G": "OL", "C": "OL", "IOL": "OL", "DL": "DL", "DE": "DL", "DT": "DL",
         "NT": "DL", "EDGE": "DL", "LB": "LB", "CB": "CB", "S": "S", "DB": "S", "K": "ST", "PK": "ST", "P": "ST", "LS": "ST"}


def recruit_status():
    """recruit_status.csv rows (name, status, position, note); '#' lines are comments."""
    path = HERE / "recruit_status.csv"
    if not path.exists():
        return []
    lines = [l for l in path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    return [{k: (v or "").strip() for k, v in r.items()} for r in csv.DictReader(lines)]


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp(db, key, at=None):
    """Record that `key` (a table, or table:season) was just refreshed; the page shows these as "Updated ..."."""
    db.execute("CREATE TABLE IF NOT EXISTS updated (key TEXT PRIMARY KEY, at TEXT)")
    db.execute("INSERT OR REPLACE INTO updated VALUES (?, ?)", (key, at or now_utc()))


def player_stats(games):
    """/games/players nests game > team > category > type > athlete; unnest to one row per stat."""
    return [
        {"game_id": g["id"], "team": t["team"], "home_away": t["homeAway"], "category": c["name"],
         "stat_type": s["name"], "athlete_id": a["id"], "athlete_name": a["name"], "stat": a["stat"]}
        for g in games for t in g["teams"] for c in t["categories"] for s in c["types"] for a in s["athletes"]
    ]


def poll_ranks(weeks):
    return [
        {"season_type": w["seasonType"], "week": w["week"], "poll": p["poll"]} | r
        for w in weeks for p in w["polls"] for r in p["ranks"]
    ]


def fetch_season(db, y):
    print(f"Season {y}")
    save(db, "teams", get("/teams/fbs", year=y), y)
    games = get("/games", year=y, seasonType="regular") + get("/games", year=y, seasonType="postseason")
    save(db, "games", games, y)
    save(db, "team_advanced", get("/stats/season/advanced", year=y), y)
    save(db, "talent", get("/talent", year=y), y)
    save(db, "rankings", poll_ranks(get("/rankings", year=y)), y)
    save(db, "roster", get("/roster", year=y, classification="fbs"), y)
    save(db, "portal", get("/player/portal", year=y), y)
    save(db, "player_usage", get("/player/usage", year=y), y)
    save(db, "player_ppa", get("/ppa/players/season", year=y), y)
    save(db, "player_season_stats", get("/stats/player/season", year=y), y)
    # this season's freshman class, every school: a player's earliest class = his year in school (CFBD's roster
    # `year` is broken), including transfers Auburn didn't recruit. 2019-2026 were backfilled once by hand
    save(db, "recruits_all", get("/recruiting/players", year=y), y)
    stats = []
    for st in ("regular", "postseason"):
        stats += player_stats(get("/games/players", year=y, team=TEAM, seasonType=st))
    save(db, "player_game_stats", stats, y)
    # play-by-play: all FBS, one call per (season type, week) that actually had FBS games
    weeks = sorted({(g["seasonType"], g["week"]) for g in games
                    if "fbs" in (g.get("homeClassification"), g.get("awayClassification"))})
    plays = []
    for st, wk in weeks:
        plays += get("/plays", year=y, week=wk, seasonType=st, classification="fbs")
        print(f"  plays {st} wk {wk}: {len(plays)} so far", end="\r")
    save(db, "plays", plays, y)


def main(argv):
    if "--test" in argv:
        return test()
    today = datetime.date.today()
    current = today.year if today.month >= 8 else today.year - 1
    db = sqlite3.connect(DB)
    if "--daily" in argv:  # 2 calls: just what moves day to day (open portal, Auburn's commits)
        save(db, "portal", get("/player/portal", year=current + 1), current + 1)
        save(db, "recruits", get("/recruiting/players", team=TEAM))
        return print(f"Done (daily). API calls left this month: {remaining}")
    boot = "--bootstrap" in argv
    seasons = list(range(current - 2, current + 1)) if boot else [int(a) for a in argv] or [current]
    if boot:  # older classes for year in school (each loaded season adds its own freshman class)
        for y in range(current - 7, current - 2):
            save(db, "recruits_all", get("/recruiting/players", year=y), y)
    for y in seasons:
        fetch_season(db, y)
    # next offseason's transfer portal (entries for the following season), for the needs board
    nxt = max(seasons) + 1
    save(db, "portal", get("/player/portal", year=nxt), nxt)
    # every school's next class: gives stars/ratings for late flips to Auburn that CFBD hasn't re-tagged yet
    save(db, "recruits_all", get("/recruiting/players", year=nxt), nxt)
    # recruits aren't season-scoped: every Auburn class, all years, one call
    save(db, "recruits", get("/recruiting/players", team=TEAM))
    db.close()
    print(f"Done. API calls left this month: {remaining}")


def test():
    db = sqlite3.connect(":memory:")
    assert flat({"a": 1, "b": {"c": 2, "d": {"e": 3}}, "f": [1, 2]}) == {"a": 1, "b_c": 2, "b_d_e": 3, "f": "[1, 2]"}
    save(db, "t", [{"x": 1}, {"x": 2, "y": {"z": 9}}], 2025)
    save(db, "t", [{"x": 5}], 2024)
    save(db, "t", [{"x": 3}], 2025)  # re-run replaces 2025 only
    assert sorted(db.execute("SELECT season, x, y_z FROM t")) == [(2024, 5, None), (2025, 3, None)]
    save(db, "r", [{"id": 1}]); save(db, "r", [{"id": 2}])  # unscoped = full replace
    assert list(db.execute("SELECT id FROM r")) == [(2,)]
    assert {k for k, _ in db.execute("SELECT key, at FROM updated")} == {"t:2024", "t:2025", "r"}
    g = [{"id": 7, "teams": [{"team": "Auburn", "homeAway": "home", "categories": [
        {"name": "passing", "types": [{"name": "YDS", "athletes": [{"id": "1", "name": "QB", "stat": "250"}]}]}]}]}]
    assert player_stats(g) == [{"game_id": 7, "team": "Auburn", "home_away": "home", "category": "passing",
                                "stat_type": "YDS", "athlete_id": "1", "athlete_name": "QB", "stat": "250"}]
    w = [{"seasonType": "regular", "week": 3, "polls": [{"poll": "AP Top 25", "ranks": [{"rank": 1, "school": "X"}]}]}]
    assert poll_ranks(w) == [{"season_type": "regular", "week": 3, "poll": "AP Top 25", "rank": 1, "school": "X"}]
    print("self-check ok")


if __name__ == "__main__":
    main(sys.argv[1:])
