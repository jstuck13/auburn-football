"""Position-group grades (0-10) for every FBS team, from auburn.db.

    python grades.py          # latest season in the db
    python grades.py 2025
    python grades.py --test   # offline self-check

Each part is an FBS percentile / 10 (8.2 = better than 82% of FBS):
  production  on-field metrics for that position group (averaged)
  talent      average recruiting rating of the group's players on this season's roster (see talent_now)
  depth       how spread the group's playing time is (1 - top player's share)
  proj_*      next season: talent redone for next year's room (see talent_next), production/depth kept
grade = weighted blend of whichever parts exist (OL has no depth data). Depth's weight grows with the
number of starters at the position (DEPTH_PER_STARTER each); production and talent split the rest 5:3.
Writes tables position_grades and grade_parts (both rebuilt each run).
"""
import sqlite3, sys
from bisect import bisect_left, bisect_right
from pathlib import Path
from fetch import recruit_status, save
import penalties

DB = Path(__file__).with_name("auburn.db")
TEAM = "Auburn"
DEPTH_PER_STARTER = 0.05
# starters on the field: 11 personnel vs a 4-3, the formations drawn on the page
STARTERS = {"QB": 1, "RB": 1, "WR": 3, "TE": 1, "OL": 5, "DL": 4, "LB": 3, "CB": 2, "S": 2,
            "ST": 0}  # special teams: one kicker / punter, so no depth part


def weights(pos):
    """QB -> depth 5%, DL -> 20%; production and talent keep their 5:3 split of the rest."""
    d = DEPTH_PER_STARTER * STARTERS[pos]
    return {"production": (1 - d) * 5 / 8, "talent": (1 - d) * 3 / 8, "depth": d}
PASS = "('Pass Reception','Pass Incompletion','Passing Touchdown','Interception'," \
       "'Pass Interception Return','Interception Return Touchdown','Sack')"


def ins(pos):
    return "(" + ",".join(f"'{p}'" for p in pos) + ")"


def adv(col):
    return f"SELECT team, {col} FROM team_advanced WHERE season = :y"


def epa(col, pos):
    return f"SELECT team, SUM({col}) FROM player_ppa WHERE season = :y AND position IN {ins(pos)} GROUP BY team"


def sack_rate(side):
    return f"SELECT {side}, AVG(playType = 'Sack') FROM plays WHERE season = :y AND playType IN {PASS} GROUP BY {side}"


def dstat(stat, pos):
    return (f"SELECT team, SUM(CAST(stat AS REAL)) FROM player_season_stats WHERE season = :y "
            f"AND category = 'defensive' AND statType = '{stat}' AND position IN {ins(pos)} GROUP BY team")


def pens_per_game(pos, side):
    """Accepted penalties by players at `pos` per game played; teams with none count as 0."""
    return (f"SELECT g.team, COALESCE(c.n, 0) * 1.0 / g.games FROM "
            f"(SELECT {side} AS team, COUNT(DISTINCT gameId) AS games FROM plays WHERE season = :y GROUP BY {side}) g "
            f"LEFT JOIN (SELECT team, COUNT(*) AS n FROM penalties WHERE season = :y AND status = 'accepted' "
            f"AND side = '{side}' AND position IN {ins(pos)} GROUP BY team) c ON c.team = g.team")


def ratio(cat, num, den):
    """Team total of statType `num` / total of `den` in one player_season_stats category (e.g. FGM / FGA)."""
    s = lambda t: f"SUM(CASE WHEN statType = '{t}' THEN CAST(stat AS REAL) END)"
    return f"SELECT team, {s(num)} / {s(den)} FROM player_season_stats WHERE season = :y AND category = '{cat}' GROUP BY team"


def usage(pos):
    return f"SELECT team, usage_overall FROM player_usage WHERE season = :y AND position IN {ins(pos)}"


def tackles(pos):
    return (f"SELECT team, CAST(stat AS REAL) FROM player_season_stats WHERE season = :y "
            f"AND category = 'defensive' AND statType = 'TOT' AND position IN {ins(pos)}")


# ponytail: many teams list secondary players only as "DB", so a CB-only group isn't comparable across
# teams. CB and S share whole-secondary depth and pass breakups; split them if a real CB/S source turns up.
DB_ALL = ["CB", "S", "DB"]
DL = ["DL", "DE", "DT", "NT", "EDGE"]
# pos: side, talent group (TGROUP), production metrics [(label, sql, +1 higher is better / -1 lower)], depth sql
POSITIONS = {
    "QB": ("offense", "QB", [
        ("QB total EPA", epa("totalPPA_all", ["QB"]), 1),
        ("Pass success rate", adv("offense_passingPlays_successRate"), 1)], usage(["QB"])),
    "RB": ("offense", "RB", [
        ("RB rushing EPA", epa("totalPPA_rush", ["RB", "FB"]), 1),
        ("Open-field yards / run", adv("offense_openFieldYards"), 1),
        ("Second-level yards / run", adv("offense_secondLevelYards"), 1)], usage(["RB", "FB"])),
    "WR": ("offense", "WR", [
        ("WR receiving EPA", epa("totalPPA_pass", ["WR"]), 1),
        ("Pass explosiveness", adv("offense_passingPlays_explosiveness"), 1)], usage(["WR"])),
    "TE": ("offense", "TE", [
        ("TE total EPA", epa("totalPPA_all", ["TE"]), 1)], usage(["TE"])),
    "OL": ("offense", "OL", [
        ("Line yards / run", adv("offense_lineYards"), 1),
        ("Stuff rate allowed", adv("offense_stuffRate"), -1),
        ("Power success", adv("offense_powerSuccess"), 1),
        ("Sack rate allowed", sack_rate("offense"), -1),
        ("OL penalties / game", pens_per_game(["OL", "OT", "G", "C"], "offense"), -1)], None),
    "DL": ("defense", "DL", [
        ("Line yards allowed", adv("defense_lineYards"), -1),
        ("Stuff rate", adv("defense_stuffRate"), 1),
        ("Front-seven havoc", adv("defense_havoc_frontSeven"), 1),
        ("Sack rate", sack_rate("defense"), 1)], tackles(DL)),
    "LB": ("defense", "LB", [
        ("Second-level yards allowed", adv("defense_secondLevelYards"), -1),
        ("Rush success allowed", adv("defense_rushingPlays_successRate"), -1),
        ("LB tackles for loss", dstat("TFL", ["LB"]), 1)], tackles(["LB"])),
    "CB": ("defense", "DB", [
        ("Pass success allowed", adv("defense_passingPlays_successRate"), -1),
        ("DB havoc", adv("defense_havoc_db"), 1),
        ("DB pass breakups", dstat("PD", DB_ALL), 1)], tackles(DB_ALL)),
    "S": ("defense", "DB", [
        ("Open-field yards allowed", adv("defense_openFieldYards"), -1),
        ("Pass explosiveness allowed", adv("defense_passingPlays_explosiveness"), -1)], tackles(DB_ALL)),
    # talent group None: kicker/punter star ratings say little, so special teams is graded on production only
    "ST": ("special", None, [
        ("Field goal %", ratio("kicking", "FGM", "FGA"), 1),
        ("Yards / punt", ratio("punting", "YDS", "NO"), 1),
        ("Kick return avg", ratio("kickReturns", "YDS", "NO"), 1),
        ("Punt return avg", ratio("puntReturns", "YDS", "NO"), 1)], None),
}


# roster / recruit / portal position -> talent group. CB and S share one: many rosters only say "DB".
# ATH / K / P / LS aren't in any: special teams is graded on production only.
TGROUP = {"QB": "QB", "RB": "RB", "FB": "RB", "WR": "WR", "TE": "TE", "OL": "OL", "OT": "OL", "G": "OL", "C": "OL",
          "IOL": "OL", "DL": "DL", "DE": "DL", "DT": "DL", "NT": "DL", "EDGE": "DL", "LB": "LB", "CB": "DB", "S": "DB", "DB": "DB"}
TLABEL = {"QB": "Quarterback", "RB": "Running back", "WR": "Receiver", "TE": "Tight end", "OL": "Offensive line",
          "DL": "Defensive line", "LB": "Linebacker", "DB": "Defensive back"}
key = lambda n: (n or "").lower().strip()


def on_roster(db, y):
    """Season y's FBS rosters: [(team, name, position, rating, first class)] for every player with a recruiting
    rating (his earliest record, any school, so transfers count). Walk-ons have none and don't count."""
    return db.execute("""SELECT r.team, r.firstName || ' ' || r.lastName, r.position, c.rating, MIN(c.year)
                         FROM roster r, json_each(r.recruitIds) j JOIN recruits_all c ON c.id = j.value
                         WHERE r.season = ? AND c.rating IS NOT NULL GROUP BY r.team, r.id""", (y,)).fetchall()


def average(room):
    """{(team, name): (talent group, rating)} -> {(team, group): average rating}"""
    out = {}
    for (t, _), (g, r) in room.items():
        out.setdefault((t, g), []).append(r)
    return {k: sum(v) / len(v) for k, v in out.items()}


def talent_now(db, y):
    """{(team, talent group): average recruiting rating of the players on season y's roster}"""
    return average({(t, key(n)): (TGROUP[p], r) for t, n, p, r, _ in on_roster(db, y) if p in TGROUP})


def talent_next(db, y, fixes=()):
    """Next season's room, built the same way for every team: season y's roster minus players out of eligibility
    (5th year or later now) and everyone in the y+1 transfer portal, plus the y+1 recruiting class and transfers
    committed in (rated by their high-school rating, like everyone else). fixes: TEAM's recruit_status.csv rows,
    since CFBD lags signings and flips. -> {(team, talent group): average rating}"""
    # ponytail: 4th-years are kept (most redshirted); a JUCO recruit's first class is his JUCO exit, so he stays a year long
    roster = on_roster(db, y)
    room = {(t, key(n)): (TGROUP[p], r) for t, n, p, r, first in roster if p in TGROUP and y - first + 1 < 5}
    was = {(t, key(n)): r for t, n, p, r, _ in roster}  # transfers keep the rating they had on last year's roster
    for t, n, p, r in db.execute("SELECT committedTo, name, position, rating FROM recruits_all "
                                 "WHERE year = ? AND committedTo IS NOT NULL AND rating IS NOT NULL", (y + 1,)):
        if p in TGROUP:
            room[(t, key(n))] = (TGROUP[p], r)
    for f in fixes:
        hit = db.execute("SELECT position, rating FROM recruits_all WHERE lower(name) = ? AND year = ? AND rating IS NOT NULL",
                         (key(f["name"]), y + 1)).fetchone()
        pos = f["position"] or (hit and hit[0])
        room.pop((TEAM, key(f["name"])), None)
        if f["status"] != "flipped" and hit and pos in TGROUP:
            room[(TEAM, key(f["name"]))] = (TGROUP[pos], hit[1])
    for n, origin, dest, pos in db.execute("SELECT firstName || ' ' || lastName, origin, destination, position "
                                           "FROM portal WHERE season = ? AND eligibility != 'Withdrawn'", (y + 1,)):
        room.pop((origin, key(n)), None)
        if dest and pos in TGROUP and (origin, key(n)) in was:
            room[(dest, key(n))] = (TGROUP[pos], was[(origin, key(n))])
    return average(room)


def pct(vals, sign=1):
    """{team: value} -> {team: 0-10 percentile}; best = 10, worst = 0, ties share the average."""
    xs = sorted(sign * v for v in vals.values())
    if len(xs) < 2:
        return {t: 5.0 for t in vals}
    out = {}
    for t, v in vals.items():
        lo, hi = bisect_left(xs, sign * v), bisect_right(xs, sign * v)
        out[t] = 10 * (lo + (hi - lo - 1) / 2) / (len(xs) - 1)
    return out


def depth(rows):
    """[(team, playing-time value)] -> {team: 1 - top player's share}."""
    tot, top = {}, {}
    for t, v in rows:
        if v and v > 0:
            tot[t] = tot.get(t, 0) + v
            top[t] = max(top.get(t, 0), v)
    return {t: 1 - top[t] / tot[t] for t in tot}


def blend(parts, w):
    """-> (weighted mean of the parts that exist, the weights actually used, re-scaled to sum to 1)."""
    have = [k for k, v in parts.items() if v is not None]
    if not have:
        return None, {}
    used = {k: w[k] / sum(w[k] for k in have) for k in have}
    return sum(used[k] * parts[k] for k in have), used


def grade_season(db, y, fixes=()):
    save(db, "penalties", penalties.build(db, y), y)
    # older feeds often don't name the player (2024: 42% vs ~74% when complete), which makes teams whose
    # games used the nameless format look clean; skip the penalty metric in those seasons
    use_pens = penalties.coverage(db, y) >= 0.6
    if not use_pens:
        print(f"  {y}: too few penalties name a player, leaving 'OL penalties / game' out of OL grades")
    fbs = {r[0] for r in db.execute("SELECT school FROM teams WHERE season = ?", (y,))}
    q = lambda sql: {t: v for t, v in db.execute(sql, {"y": y}) if t in fbs and v is not None}
    grades, parts = [], []
    now = talent_now(db, y)
    nxt = talent_next(db, y, fixes) if db.execute("SELECT 1 FROM recruits_all WHERE year = ?", (y + 1,)).fetchone() else {}
    for pos, (side, rgroup, metrics, depth_sql) in POSITIONS.items():
        prod = {}  # team -> [metric scores]
        for label, sql, sign in metrics:
            if "FROM penalties" in sql and not use_pens:
                continue
            vals = q(sql)
            for t, s in pct(vals, sign).items():
                prod.setdefault(t, []).append(s)
                parts.append({"team": t, "pos": pos, "part": "production", "metric": label, "value": vals[t], "score": s})
        talent_vals = {t: now[(t, rgroup)] for t in fbs if (t, rgroup) in now}
        talent = pct(talent_vals)
        depth_vals = depth((t, v) for t, v in db.execute(depth_sql, {"y": y}) if t in fbs) if depth_sql else {}
        dep = pct(depth_vals)
        for t, s in talent.items():
            parts.append({"team": t, "pos": pos, "part": "talent", "metric": f"{TLABEL[rgroup]} recruit rating (players on roster)", "value": talent_vals[t], "score": s})
        for t, s in dep.items():
            parts.append({"team": t, "pos": pos, "part": "depth", "metric": "Playing-time spread", "value": depth_vals[t], "score": s})
        proj_vals = {t: nxt[(t, rgroup)] for t in fbs if (t, rgroup) in nxt}
        proj = pct(proj_vals)
        for t in sorted(fbs):
            p = {"production": sum(prod[t]) / len(prod[t]) if t in prod else None,
                 "talent": talent.get(t), "depth": dep.get(t)}
            grade, used = blend(p, weights(pos))
            proj_grade = blend(p | {"talent": proj[t]}, weights(pos))[0] if t in proj else None if rgroup else grade
            grades.append({"team": t, "side": side, "pos": pos, **p, "grade": grade,
                           **{f"w_{k}": used.get(k) for k in p},
                           "proj_talent_value": proj_vals.get(t), "proj_talent": proj.get(t), "proj_grade": proj_grade})
    save(db, "position_grades", grades, y)
    save(db, "grade_parts", parts, y)
    return [g for g in grades if g["team"] == TEAM]


def main(argv):
    if "--test" in argv:
        return test()
    db = sqlite3.connect(DB)
    latest = db.execute("SELECT MAX(season) FROM team_advanced").fetchone()[0]
    for y in [int(a) for a in argv] or [latest]:
        print(f"\n{TEAM} {y}   grade   prod  talent  depth   next yr: talent  grade")
        f = lambda v: f"{v:6.1f}" if v is not None else "   n/a"
        # recruit_status.csv is about the class still signing, so it only applies to the latest season
        for g in grade_season(db, y, recruit_status() if y == latest else ()):
            print(f"  {g['side']:<8}{g['pos']:<3} {f(g['grade'])}  {f(g['production'])} {f(g['talent'])} {f(g['depth'])}"
                  f"          {f(g['proj_talent'])} {f(g['proj_grade'])}")


def test():
    assert pct({"a": 1, "b": 2, "c": 3}) == {"a": 0, "b": 5, "c": 10}
    assert pct({"a": 1, "b": 2, "c": 3}, -1) == {"a": 10, "b": 5, "c": 0}
    assert pct({"a": 1, "b": 1, "c": 3}) == {"a": 2.5, "b": 2.5, "c": 10}
    d = depth([("x", 90), ("x", 10), ("y", 50), ("y", 50), ("z", 0)])
    assert d.keys() == {"x", "y"} and round(d["x"], 9) == 0.1 and d["y"] == 0.5
    assert weights("QB")["depth"] == 0.05 and weights("DL")["depth"] == 0.2
    for pos in STARTERS:
        w = weights(pos)
        assert abs(sum(w.values()) - 1) < 1e-9 and abs(w["production"] / w["talent"] - 5 / 3) < 1e-9
    w = {"production": 0.5, "talent": 0.3, "depth": 0.2}
    g, used = blend({"production": 8, "talent": 6, "depth": 4}, w)
    assert abs(g - (0.5 * 8 + 0.3 * 6 + 0.2 * 4)) < 1e-9 and used == w
    g, used = blend({"production": 8, "talent": 6, "depth": None}, w)       # OL: depth's share re-spread
    assert abs(g - (4 + 1.8) / 0.8) < 1e-9 and "depth" not in used and abs(sum(used.values()) - 1) < 1e-9
    assert blend({"production": None, "talent": None, "depth": None}, w) == (None, {})
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE roster (season, team, id, firstName, lastName, position, recruitIds)")
    db.execute("CREATE TABLE recruits_all (id, committedTo, name, position, rating, year)")
    db.execute("CREATE TABLE portal (season, firstName, lastName, origin, destination, position, eligibility)")
    db.executemany("INSERT INTO roster VALUES (2026,?,?,?,?,?,?)", [
        ("Auburn", 1, "Old", "Guy", "CB", '["r1"]'),       # 5th year: out of eligibility
        ("Auburn", 2, "Stays", "", "S", '["r2", "r2b"]'),   # two records: the earliest one counts
        ("Auburn", 3, "Leaves", "", "CB", '["r3"]'),        # enters the portal
        ("Auburn", 4, "Walk", "On", "DB", '[]'),            # no rating: not counted
        ("Ohio State", 5, "Comes", "", "S", '["r5"]'),      # transfers in, keeps his rating
        ("Ohio State", 6, "Buck", "", "QB", '["r6"]')])
    db.executemany("INSERT INTO recruits_all VALUES (?,?,?,?,?,?)", [
        ("r1", "Auburn", "Old Guy", "CB", 0.99, 2022), ("r2", "Auburn", "Stays", "S", 0.90, 2024),
        ("r2b", "X", "Stays", "S", 0.70, 2025), ("r3", "Auburn", "Leaves", "CB", 0.95, 2025),
        ("r5", "Ohio State", "Comes", "CB", 0.88, 2023), ("r6", "Ohio State", "Buck", "QB", 0.93, 2025),
        ("r7", "Auburn", "Flip", "CB", 0.97, 2027), ("r8", "Auburn", "Frosh", "CB", 0.80, 2027)])
    db.executemany("INSERT INTO portal VALUES (2027,?,?,?,?,?,?)", [
        ("Leaves", "", "Auburn", None, "CB", "Immediate"), ("Comes", "", "Ohio State", "Auburn", "S", "Immediate"),
        ("Buck", "", "Ohio State", "Auburn", "QB", "Withdrawn")])
    now = talent_now(db, 2026)
    assert abs(now[("Auburn", "DB")] - (0.99 + 0.90 + 0.95) / 3) < 1e-9 and now[("Ohio State", "DB")] == 0.88, now
    nt = talent_next(db, 2026, [{"name": "Flip", "status": "flipped", "position": ""}])
    assert abs(nt[("Auburn", "DB")] - (0.90 + 0.80 + 0.88) / 3) < 1e-9, nt
    assert nt[("Ohio State", "QB")] == 0.93 and ("Ohio State", "DB") not in nt and ("Auburn", "QB") not in nt
    print("self-check ok")


if __name__ == "__main__":
    main(sys.argv[1:])
