"""Build auburn.html (a single self-contained page) from auburn.db.

    python site.py               # every graded season, with a season switcher
    python site.py 2025 2026     # only these seasons

Run after fetch.py + grades.py. Open auburn.html in any browser; no server needed.
"""
import csv, datetime, json, re, sqlite3, subprocess, sys
from pathlib import Path

HERE = Path(__file__).parent
from fetch import GROUP, recruit_status
TEAM = "Auburn"
# Bump on every change to how the site works or looks (not on data refreshes), newest first; shown in the footer.
CHANGES = [
    ("1.14", "2026-12-03", "A 'tap to refresh' bar appears when a newer version or newer data is out"),
    ("1.13", "2026-12-03", "News tab says how many new headlines the last check found"),
    ("1.12", "2026-12-03", "Grades weighted 80% production / 20% talent, depth shown but not counted (the mix that best predicts next season's results); open-portal players ranked by how much they'd lift Auburn"),
    ("1.11", "2026-12-03", "Talent counts only players actually on the roster (transfers out no longer count, transfers in do); tight ends graded on their own talent"),
    ("1.10", "2026-12-03", "Next-season projection: each position's talent and grade with next year's room, and where each recruit ranks in it"),
    ("1.9", "2026-12-03", "Home tab on phones, roster balance by class year with thin-pipeline flags, dark mode, phone alerts"),
    ("1.8", "2026-12-03", "Needs tab lists every recruit in the class; classes split by year"),
    ("1.7", "2026-12-03", "Updates run on GitHub's servers, so the laptop can be off; edit recruit statuses from the GitHub app"),
    ("1.6", "2026-12-03", "\"Updated\" time on every section; version number and this list"),
    ("1.5", "2026-12-02", "Phone version: GitHub Pages, app icon, tab bar, slide-up details; daily portal + commits refresh"),
    ("1.4", "2026-12-02", "Graduation on the needs board, matchup view, special teams grade, recruit news alerts"),
    ("1.3", "2026-12-02", "Signed / committed / flipped from official signing lists; news feed every 3 hours"),
    ("1.2", "2026-12-02", "Transfer portal + needs board, Elo power ranking and schedule, weekly auto-refresh"),
    ("1.1", "2026-12-02", "OL penalties, game logs, 2024–2026 seasons with a season switcher"),
    ("1.0", "2026-12-02", "Position grades on offense / defense formations, group and player cards"),
]
# roster / recruiting position -> grade group


FLIP = re.compile(r"\b(flip|flips|flipped|flipping|decommit\w*|de-commit\w*|backs off|reopens?)\b", re.I)
SIGN = re.compile(r"\b(signs|signed|signing with|inks|inked)\b", re.I)


def hint(text):
    """Headline + snippet -> 'possible flip' / 'may have signed' / None (flip words win)."""
    return "possible flip" if FLIP.search(text) else "may have signed" if SIGN.search(text) else None


def edited(path):
    """When `path` last changed: its last git commit (a fresh checkout resets file times), else the file time."""
    try:
        at = subprocess.run(["git", "log", "-1", "--format=%cI", "--", path.name], cwd=HERE,
                            capture_output=True, text=True).stdout.strip()
        if at:
            return datetime.datetime.fromisoformat(at).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except OSError:
        pass
    return path.exists() and datetime.datetime.fromtimestamp(
        path.stat().st_mtime, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") or None


def build(db, y, latest):
    db.row_factory = sqlite3.Row
    rows = lambda sql, *a: [dict(r) for r in db.execute(sql, a)]

    groups = {}
    for g in rows("""SELECT * FROM (SELECT *, RANK() OVER (PARTITION BY pos ORDER BY grade DESC) AS rank,
                     RANK() OVER (PARTITION BY pos ORDER BY proj_grade IS NULL, proj_grade DESC) AS proj_rank,
                     COUNT(*) OVER (PARTITION BY pos) AS of FROM position_grades WHERE season = ? AND grade IS NOT NULL)
                     WHERE team = ?""", y, TEAM):
        groups[g["pos"]] = {k: g.get(k) for k in ("side", "grade", "production", "talent", "depth", "rank", "of",
                                                      "w_production", "w_talent", "w_depth")} | {"parts": []}
        if y == latest and g.get("proj_grade") is not None:  # next season's projection (grades.next_talent)
            groups[g["pos"]]["proj"] = {"grade": g["proj_grade"], "talent": g["proj_talent"], "rank": g["proj_rank"]}
    for p in rows("SELECT pos, part, metric, value, score FROM grade_parts WHERE season = ? AND team = ? ORDER BY rowid", y, TEAM):
        groups[p.pop("pos")]["parts"].append(p)

    stats = {}
    for s in rows("SELECT playerId, category, statType, stat FROM player_season_stats WHERE season = ? AND team = ?", y, TEAM):
        stats.setdefault(s["playerId"], {}).setdefault(s["category"], {})[s["statType"]] = s["stat"]
    ppa = {p["id"]: p for p in rows("SELECT id, averagePPA_all, totalPPA_all FROM player_ppa WHERE season = ? AND team = ?", y, TEAM)}
    # each player's earliest recruiting class (any school's, so transfers count) -> recruit card + year in school.
    # ponytail: a JUCO-only recruit's class is his JUCO exit year, so his year here runs ~2 low
    recruit = {}
    for r in rows("""SELECT r.id AS rid, c.stars, c.rating, c.ranking, c.year, c.school FROM roster r, json_each(r.recruitIds) j
                     JOIN (SELECT id, stars, rating, ranking, year, school FROM recruits UNION
                           SELECT id, stars, rating, ranking, year, school FROM recruits_all) c ON c.id = j.value
                     WHERE r.season = ? AND r.team = ? ORDER BY c.year DESC""", y, TEAM):
        recruit[r["rid"]] = r  # earliest year wins (rows come latest first)

    pens = {}  # player id -> [[penalty, count, yards], ...] (accepted only)
    for r in rows("""SELECT player_id, penalty, COUNT(*) AS n, COALESCE(SUM(yards), 0) AS yds FROM penalties
                     WHERE season = ? AND team = ? AND status = 'accepted' GROUP BY 1, 2 ORDER BY n DESC""", y, TEAM):
        pens.setdefault(r["player_id"], []).append([r["penalty"], r["n"], r["yds"]])

    # game logs: player id -> {game id: {category: {statType: stat}}}, plus per-game penalties
    log = {}
    for s in rows("""SELECT athlete_id, game_id, category, stat_type, stat FROM player_game_stats
                     WHERE season = ? AND team = ? ORDER BY rowid""", y, TEAM):
        log.setdefault(s["athlete_id"], {}).setdefault(s["game_id"], {}).setdefault(s["category"], {})[s["stat_type"]] = s["stat"]
    for r in rows("""SELECT player_id, game_id, penalty, yards FROM penalties
                     WHERE season = ? AND team = ? AND status = 'accepted'""", y, TEAM):
        pg = log.setdefault(r["player_id"], {}).setdefault(r["game_id"], {}).setdefault("penalties", {})
        pg[r["penalty"]] = pg.get(r["penalty"], 0) + 1

    players = []
    for r in rows("SELECT * FROM roster WHERE season = ? AND team = ? ORDER BY jersey", y, TEAM):
        p = ppa.get(r["id"])
        players.append({
            "id": r["id"], "name": f"{r['firstName']} {r['lastName']}", "jersey": r["jersey"], "pos": r["position"],
            "group": GROUP.get(r["position"]), "ht": r["height"], "wt": r["weight"],
            "home": ", ".join(x for x in (r["homeCity"], r["homeState"]) if x),
            "recruit": recruit.get(r["id"]), "yr": r["id"] in recruit and y - recruit[r["id"]]["year"] + 1 or None,
            "stats": stats.get(r["id"], {}),
            "epa": p and {"avg": p["averagePPA_all"], "total": p["totalPPA_all"]}, "pens": pens.get(r["id"], []), "log": log.get(r["id"], {}),
        })

    # latest season: every future class, with recruit_status.csv overriding CFBD (which lags signings and flips);
    # past seasons: just the next class, which has long since signed
    past = y < latest
    cols = "name, position, stars, rating, ranking, school, city, stateProvince AS state, year"
    incoming = rows(f"SELECT {cols} FROM recruits WHERE committedTo = ? AND year {'=' if past else '>'} ?",
                    TEAM, y + 1 if past else y)
    for c in incoming:
        c["status"] = "signed" if past else "committed"
    if not past:
        have = {c["name"].lower(): c for c in incoming}
        for s in recruit_status():
            c = have.get(s["name"].lower())
            if not c:  # an Auburn signee CFBD still has elsewhere (late flip) or not at all
                c = (rows(f"SELECT {cols} FROM recruits_all WHERE lower(name) = ? AND year = ?", s["name"].lower(), y + 1)
                     or [{"name": s["name"], "year": y + 1}])[0]
                if not (s["position"] or c.get("position")):
                    print(f"  recruit_status.csv: '{s['name']}' isn't in CFBD; add a position")
                incoming.append(c)
            c.update(status=s["status"], note=s["note"] or None)
            if s["position"]:
                c["position"] = s["position"]
    for c in incoming:
        c["group"] = GROUP.get(c.get("position"))
    incoming.sort(key=lambda c: (c["status"] == "flipped", -(c.get("rating") or 0)))

    # transfer portal: this season's moves, plus (latest season only) the open portal for next season
    def portal(season, where):
        return [dict(p, group=GROUP.get(p["position"])) for p in rows(
            f"""SELECT firstName || ' ' || lastName AS name, position, origin, destination, stars, rating, eligibility
                FROM portal WHERE season = ? AND {where} ORDER BY rating DESC NULLS LAST""", season, *([TEAM] if "?" in where else []))]
    transfers = {"season": y, "in": portal(y, "destination = ?"), "out": portal(y, "origin = ?")}
    if not past:
        best = {}  # group -> uncommitted portal players, biggest lift to TEAM's projected grade first (grades.open_portal)
        have = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'portal_impact'").fetchone()
        for p in rows("""SELECT name, position, origin, stars, rating, talent_gain, grade_gain, pos AS "group" FROM portal_impact
                         WHERE season = ? ORDER BY talent_gain DESC, rating DESC""", y) if have else []:
            if len(best.setdefault(p["group"], [])) < 8:
                best[p["group"]].append(p)
        transfers["next"] = {"season": y + 1, "in": portal(y + 1, "destination = ?"), "out": portal(y + 1, "origin = ?"), "best": best}

    # schedule + power ranking: Elo after each game, Auburn's Elo rank among FBS after each week, AP ranks
    fbs = {r[0] for r in db.execute("SELECT school FROM teams WHERE season = ?", (y,))}
    ap = {(r["season_type"], r["week"], r["school"]): r["rank"] for r in rows(
        "SELECT season_type, week, school, rank FROM rankings WHERE season = ? AND poll = 'AP Top 25'", y)}
    elo, elo_rank = {}, {}  # team -> latest Elo; (season type, week) -> Auburn's rank after that week
    all_games = rows("""SELECT seasonType, week, homeTeam, awayTeam, homePostgameElo, awayPostgameElo FROM games
                        WHERE season = ? AND completed ORDER BY seasonType = 'postseason', week""", y)
    for i, g in enumerate(all_games):
        for t, e in ((g["homeTeam"], g["homePostgameElo"]), (g["awayTeam"], g["awayPostgameElo"])):
            if t in fbs and e:
                elo[t] = e
        nxt = all_games[i + 1] if i + 1 < len(all_games) else None
        if TEAM in elo and (not nxt or (nxt["seasonType"], nxt["week"]) != (g["seasonType"], g["week"])):  # end of a week
            elo_rank[(g["seasonType"], g["week"])] = 1 + sum(e > elo[TEAM] for e in elo.values())

    games = rows("""SELECT id, week, seasonType, homeTeam, awayTeam, homePoints, awayPoints, homePostgameElo, awayPostgameElo
                    FROM games WHERE season = ? AND completed AND (homeTeam = ? OR awayTeam = ?) ORDER BY startDate""", y, TEAM, TEAM)
    sched = []  # a list, not a dict: JS would re-sort numeric game-id keys
    for g in games:
        home = g["homeTeam"] == TEAM
        us, them = (g["homePoints"], g["awayPoints"]) if home else (g["awayPoints"], g["homePoints"])
        opp = g["awayTeam"] if home else g["homeTeam"]
        sched.append({"id": g["id"], "wk": g["week"] if g["seasonType"] == "regular" else "Bowl", "team": opp,
                      "opp": ("vs " if home else "at ") + opp, "opp_ap": ap.get((g["seasonType"], g["week"], opp)),
                      "res": f"{'W' if us > them else 'L'} {us}-{them}",
                      "elo": g["homePostgameElo"] if home else g["awayPostgameElo"],
                      "elo_rank": elo_rank.get((g["seasonType"], g["week"]))})
    wins = sum(s["res"][0] == "W" for s in sched)
    last_poll = rows("""SELECT poll, rank FROM rankings WHERE season = ? AND school = ? AND poll IN ('AP Top 25', 'Playoff Committee Rankings')
                        AND week = (SELECT MAX(week) FROM rankings WHERE season = ? AND poll = rankings.poll AND season_type = 'regular')""", y, TEAM, y)
    polls = {r["poll"]: r["rank"] for r in last_poll}
    logo = json.loads(db.execute("SELECT logos FROM teams WHERE season = ? AND school = ?", (y, TEAM)).fetchone()[0])

    # matchup view: every FBS team's grades, and the next game on the schedule (if CFBD has one yet)
    league = {}
    for r in rows("SELECT team, pos, grade FROM position_grades WHERE season = ? AND grade IS NOT NULL", y):
        league.setdefault(r["team"], {})[r["pos"]] = round(r["grade"], 1)
    abbr = {r["school"]: r["abbreviation"] for r in rows("SELECT school, abbreviation FROM teams WHERE season = ?", y)}
    nxt = rows("""SELECT homeTeam, awayTeam, week, seasonType FROM games WHERE season = ? AND NOT completed
                  AND (homeTeam = ? OR awayTeam = ?) ORDER BY startDate LIMIT 1""", y, TEAM, TEAM)
    next_game = nxt and {"team": nxt[0]["awayTeam"] if nxt[0]["homeTeam"] == TEAM else nxt[0]["homeTeam"],
                         "home": nxt[0]["homeTeam"] == TEAM,
                         "wk": nxt[0]["week"] if nxt[0]["seasonType"] == "regular" else "Bowl"} or None

    # latest season only: recent headlines (news.py), tagged with any incoming recruit they name
    # alerts: a headline naming a still-only-committed recruit with flip/sign words -> recruit_status.csv may be stale
    news, alerts, news_new = [], [], None
    if y == latest and db.execute("SELECT 1 FROM sqlite_master WHERE name = 'news'").fetchone():
        news = rows("SELECT title, snippet, source, link, published FROM news ORDER BY published DESC LIMIT 30")
        news_new = db.execute("SELECT COUNT(*) FROM news WHERE seen = (SELECT at FROM updated WHERE key = 'news')").fetchone()[0]
        for n in news:
            text = f"{n['title']} {n['snippet']}"
            named = [c for c in incoming if c["name"].lower() in text.lower()]
            n["recruits"] = [c["name"] for c in named]
            for c in named:
                if c["status"] == "committed" and hint(text) and c["name"] not in {a["name"] for a in alerts}:
                    alerts.append({"name": c["name"], "kind": hint(text), **{k: n[k] for k in ("title", "link", "source")}})

    # when each part's data was last refreshed (fetch.stamp), UTC; None = not since tracking began
    upd = dict(db.execute("SELECT key, at FROM updated")) if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'updated'").fetchone() else {}
    status_file = HERE / "recruit_status.csv"
    updated = {"grades": upd.get(f"position_grades:{y}"), "needs": upd.get(f"portal:{y + 1}"), "season": upd.get(f"games:{y}"),
               "news": upd.get("news"), "news_new": news_new, "commits": upd.get("recruits"),
               "statuses": edited(status_file)}

    return {"updated": updated, "news": news, "alerts": alerts, "league": league, "abbr": abbr, "next_game": next_game, "team": TEAM, "season": y, "record": f"{wins}-{len(games) - wins}", "logo": logo[1] if len(logo) > 1 else logo[0],
            "groups": groups, "players": players, "incoming": incoming, "games": sched, "transfers": transfers,
            "polls": polls, "fbs_teams": len(fbs)}


def main(argv):
    if "--test" in argv:
        assert hint("Auburn flips 4-star TE from Virginia Tech") == "possible flip"
        assert hint("Four-star LB decommits from Auburn") == "possible flip"
        assert hint("Auburn signee inks with Tigers") == "may have signed"
        assert hint("Auburn commit visits campus") is None
        assert hint("Flipped commit signs elsewhere") == "possible flip"
        return print("self-check ok")
    db = sqlite3.connect(HERE / "auburn.db")
    seasons = [int(a) for a in argv] or [r[0] for r in db.execute("SELECT DISTINCT season FROM position_grades ORDER BY 1")]
    latest = max(seasons)
    data = json.dumps({y: build(db, y, latest) for y in seasons}).replace("</", "<\\/")
    stamp = {"version": CHANGES[0][0], "built": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    (HERE / "version.json").write_text(json.dumps(stamp))  # the page polls this to offer a refresh when a newer build is out
    site = json.dumps(stamp | {"changes": CHANGES}).replace("</", "<\\/")
    html = (HERE / "template.html").read_text(encoding="utf-8").replace("/*DATA*/null", data).replace("/*SITE*/null", site)
    (HERE / "auburn.html").write_text(html, encoding="utf-8")
    print(f"Wrote auburn.html ({TEAM} {', '.join(map(str, seasons))})")


if __name__ == "__main__":
    main(sys.argv[1:])
