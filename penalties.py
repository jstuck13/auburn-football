"""Parse penalties out of play-by-play text into a `penalties` table, one row per named player.

    "PENALTY AUB Holding (#72 C.Best) 10 yards from AUB46 to AUB36. NO PLAY"
      -> team Auburn, player #72 Best, Holding, accepted, 10 yards

The text's team abbreviations don't match CFBD's (and repeat, e.g. "MSU"), so the team is found by
matching jersey + last name against the play's offense and defense rosters.
grades.py runs this automatically; `python penalties.py --test` runs the self-check.
"""
import re, sys

# Three feed formats over the years:
#   2026:  PENALTY AUB Holding (#72 C.Best) 10 yards
#   2024:  PENALTY NOTREDAME holding (Gray, Christian) 5 yards   /   Notre Dame Penalty, False Start (Anthonie Knapp)
PEN = re.compile(
    r"(?:PENALTY\s+(?P<abbr>[^\s#]\S*)\s+|Penalty,\s+)(?P<name>[A-Za-z][A-Za-z .'/-]*?)\s*"
    r"(?:\((?:#(?P<jersey>\d+)\s+)?(?P<who>[^)]+)\))?\s*"
    r"(?:(?P<yards>\d+)\s+yards|(?P<declined>declined)|(?P<offset>off-?setting)|(?<=\))|(?=[.,]|$))")
SUFFIX = {"jr", "sr", "ii", "iii", "iv", "v"}


def name_key(first, last):
    """-> (first initial, [last-name tokens]) in lowercase, suffixes dropped."""
    toks = [t for t in re.split(r"[\s.]+", (last or "").lower()) if t and t not in SUFFIX]
    return (first or "").strip().lower()[:1], toks


def who_key(who):
    """'C.Best' / 'Gray, Christian' / 'Gray,Christian' / 'Anthonie Knapp Jr.' -> (initial, last tokens)."""
    who = who.strip()
    if "," in who:
        last, first = who.split(",", 1)
    elif "." in who.split()[0]:
        first, last = who.split(".", 1)
    else:
        first, _, last = who.partition(" ")
    return name_key(first, last)


def parse(text):
    """-> [{penalty, jersey, first, last, status, yards}] for fouls that name a player; offsetting fouls skipped."""
    out = []
    for m in PEN.finditer(text or ""):
        if m["offset"] or not m["who"] or "yard" in m["who"].lower():  # "(10 Yards)" is yardage, not a player
            continue
        first, toks = who_key(m["who"])
        if not toks:
            continue
        out.append({
            "penalty": m["name"].strip().removeprefix("St ").title(),  # "St" = tail of a 2-word abbr like "MICH St"
            "jersey": int(m["jersey"]) if m["jersey"] else None,
            "first": first, "last": toks[0],
            "status": "declined" if m["declined"] else "accepted",
            "yards": int(m["yards"]) if m["yards"] else None,
        })
    return out


def same_player(p, jersey, first, last_toks):
    """Jersey + last name when the feed gives a jersey; otherwise first initial + last name."""
    last_ok = any(t[:5] == p["last"][:5] for t in last_toks)
    return last_ok and (p["jersey"] == jersey if p["jersey"] is not None else p["first"] == first)


def build(db, y):
    roster = {}  # team -> [(jersey, first initial, last tokens, id, position)]
    for team, jersey, first, last, pid, pos in db.execute(
            "SELECT team, jersey, firstName, lastName, id, position FROM roster WHERE season = ?", (y,)):
        roster.setdefault(team, []).append((jersey, *name_key(first, last), pid, pos))
    rows = []
    for game, play, off, dfn, text in db.execute(
            "SELECT gameId, id, offense, defense, playText FROM plays WHERE season = ? AND playText LIKE '%penalty%'", (y,)):
        for p in parse(text):
            hits = [(team, side, r) for team, side in ((off, "offense"), (dfn, "defense"))
                    for r in roster.get(team, []) if same_player(p, r[0], r[1], r[2])]
            if len(hits) != 1:  # unmatched (non-FBS opponent, missing roster) or ambiguous: skip
                continue
            team, side, (_, _, _, pid, pos) = hits[0]
            rows.append({"game_id": game, "play_id": play, "team": team, "side": side, "player_id": pid,
                         "position": pos, "jersey": p["jersey"], "penalty": p["penalty"],
                         "status": p["status"], "yards": p["yards"]})
    return rows


def coverage(db, y):
    """Share of penalty plays whose text names a player. Older feeds often don't ("False Start (-5 Yards)")."""
    texts = [t for (t,) in db.execute("SELECT playText FROM plays WHERE season = ? AND playText LIKE '%penalty%'", (y,))]
    return sum(bool(parse(t)) for t in texts) / len(texts) if texts else 0


def test():
    t = "rush left for 0 yards (#14 D.Cobbs) PENALTY AUB Holding (#72 C.Best) 10 yards from AUB46 to AUB36. NO PLAY"
    assert parse(t) == [{"penalty": "Holding", "jersey": 72, "first": "c", "last": "best", "status": "accepted", "yards": 10}]
    assert parse("PENALTY UNT False Start (#71 J.Williams IV) 4 yards from UNT08")[0]["last"] == "williams"
    # older formats: no jersey, "Last, First" or "First Last"
    old = parse("intercepted by Gray, Christian, PENALTY NOTREDAME holding (Gray, Christian) 5 yards to the NOTREDAME4")
    assert old == [{"penalty": "Holding", "jersey": None, "first": "c", "last": "gray", "status": "accepted", "yards": 5}]
    assert parse("PENALTY UND Pass Interference (Gray,Christian) 15 yards")[0]["last"] == "gray"
    a = parse("Notre Dame Penalty, False Start (Anthonie Knapp Jr.) to the ND 33")
    assert a == [{"penalty": "False Start", "jersey": None, "first": "a", "last": "knapp", "status": "accepted", "yards": None}]
    assert parse("Auburn Penalty, Holding (Cole Best) declined")[0]["status"] == "declined"
    assert parse("Auburn Penalty, Offside (5 Yards) to the AUB 30") == []         # yardage, not a player
    # matching: jersey when present, else first initial + last name; multi-word last names match any token
    assert same_player(parse(t)[0], 72, "x", ["best"]) and not same_player(parse(t)[0], 71, "c", ["best"])
    assert same_player(old[0], None, "c", ["gray"]) and not same_player(old[0], None, "j", ["gray"])
    assert same_player(parse("Tech Penalty, Holding (Tim Van Dyke)")[0], 1, "t", ["van", "dyke"])
    assert parse("PENALTY BCU Pass Interference (#3 A.Bee) declined")[0]["status"] == "declined"
    assert parse("PENALTY NDSU False Start. NO PLAY") == []                      # no player named
    assert parse("PENALTY DEL Holding (#5 A.B) offsetting MC Holding offsetting") == []
    assert parse("PENALTY #17 I.Uvaydov kick attempt good") == []                # feed garbage
    assert parse("PENALTY GT  Roughing The Passer (#9 X.Yy) 15 yards")[0]["penalty"] == "Roughing The Passer"
    assert parse("PENALTY MICH St Holding (#70 Z.Zed) 10 yards")[0]["penalty"] == "Holding"
    two = parse("PENALTY FSU Tripping (#65 A.Otto) 15 yards ... PENALTY FSU Face Mask (#2 B.Cc) 15 yards")
    assert [p["penalty"] for p in two] == ["Tripping", "Face Mask"]
    print("self-check ok")


if __name__ == "__main__":
    if "--test" in sys.argv:
        test()
