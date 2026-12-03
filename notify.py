"""Push a phone notification (ntfy.sh) when something new happens for Auburn.

    python notify.py          # after site.py; needs NTFY_TOPIC (a secret on GitHub)
    python notify.py --test   # offline self-check

Events: an Auburn player enters the transfer portal, a transfer commits to Auburn, a recruit commits to Auburn,
a commit drops off CFBD's Auburn list (decommit or flip), a headline suggests a still-committed recruit flipped/signed.
Each event is sent once: sent keys are kept in auburn.db's `notified` table. The very first run only records what's
already there, so subscribing doesn't start with a flood.
"""
import importlib.util, os, sqlite3, sys, urllib.request
from pathlib import Path

HERE = Path(__file__).parent
MAX_SINGLE = 6  # more new events than this in one run -> one summary notification instead


def load_site():
    """site.py by path: `import site` would get Python's built-in site module."""
    spec = importlib.util.spec_from_file_location("auburn_site", HERE / "site.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def events(d):
    """This season's page data -> {key: (title, message, link)} for everything currently true."""
    out, nxt = {}, d["transfers"].get("next") or {}
    for p in nxt.get("out", []):
        out[f"portal-out:{p['name']}"] = ("Auburn player entered the portal",
                                          f"{p['name']} ({p['position']}) is in the transfer portal.", None)
    for p in nxt.get("in", []):
        out[f"portal-in:{p['name']}"] = ("Transfer committed to Auburn",
                                         f"{p['name']} ({p['position']}, from {p['origin']}) is coming to Auburn.", None)
    for c in d["incoming"]:
        if c["status"] != "flipped":
            stars = f"{c['stars']}-star " if c.get("stars") else ""
            out[f"commit:{c['name']}"] = ("New Auburn commit", f"{c['name']}, {stars}{c.get('position') or ''} "
                                          f"from {c.get('school') or 'unknown school'} ({c['year']} class).", None)
    for a in d.get("alerts", []):
        out[f"alert:{a['name']}:{a['kind']}"] = (f"Recruit news: {a['name']} {a['kind']}", a["title"], a["link"])
    return out


def to_send(now, sent):
    """-> (new event keys, commit keys that disappeared). Dropped commits are re-armed so a re-commit alerts again."""
    new = [k for k in now if k not in sent]
    dropped = [k for k in sent if k.startswith("commit:") and k not in now]
    return new, dropped


def push(topic, title, message, link=None):
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=message.encode("utf-8"), method="POST",
                                 headers={"Title": title.encode("ascii", "replace").decode(), "Tags": "football"}
                                 | ({"Click": link} if link else {}))
    urllib.request.urlopen(req, timeout=30).close()


def main(argv):
    if "--test" in argv:
        return test()
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        return print("notify: no NTFY_TOPIC, skipping")
    db = sqlite3.connect(HERE / "auburn.db")
    first = not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'notified'").fetchone()
    db.execute("CREATE TABLE IF NOT EXISTS notified (key TEXT PRIMARY KEY)")
    site = load_site()
    latest = db.execute("SELECT MAX(season) FROM position_grades").fetchone()[0]
    now = events(site.build(db, latest, latest))
    sent = {k for (k,) in db.execute("SELECT key FROM notified")}
    new, dropped = to_send(now, sent)
    msgs = [] if first else [now[k] for k in new] + [
        ("Commit dropped", f"{k.split(':', 1)[1]} is no longer listed as an Auburn commit (decommit or flip?).", None)
        for k in dropped]
    try:
        if len(msgs) > MAX_SINGLE:
            push(topic, f"{len(msgs)} Auburn updates", "\n".join(f"- {m}" for _, m, _ in msgs[:20]),
                 "https://jstuck13.github.io/auburn-football/")
        else:
            for title, message, link in msgs:
                push(topic, title, message, link)
    except OSError as e:  # never fail the site update over a notification
        return print(f"notify: couldn't reach ntfy ({e}); will retry next run")
    db.executemany("INSERT OR IGNORE INTO notified VALUES (?)", [(k,) for k in new])
    db.executemany("DELETE FROM notified WHERE key = ?", [(k,) for k in dropped])
    db.commit()
    print(f"notify: first run, recorded {len(new)} existing items" if first else f"notify: sent {len(msgs)}")


def test():
    d = {"transfers": {"next": {"out": [{"name": "A B", "position": "CB"}], "in": []}},
         "incoming": [{"name": "C D", "status": "signed", "stars": 4, "position": "WR", "school": "X", "year": 2027},
                      {"name": "E F", "status": "flipped", "year": 2027}],
         "alerts": [{"name": "C D", "kind": "possible flip", "title": "T", "link": "https://x"}]}
    ev = events(d)
    assert set(ev) == {"portal-out:A B", "commit:C D", "alert:C D:possible flip"}
    assert "4-star WR" in ev["commit:C D"][1] and ev["alert:C D:possible flip"][2] == "https://x"
    new, dropped = to_send(ev, {"commit:C D", "commit:G H", "portal-out:Z"})
    assert sorted(new) == ["alert:C D:possible flip", "portal-out:A B"] and dropped == ["commit:G H"]
    print("self-check ok")


if __name__ == "__main__":
    main(sys.argv[1:])
