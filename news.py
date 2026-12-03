"""Pull Auburn football headlines from Google News (via SerpApi) into auburn.db's `news` table.

    python news.py           # one search (rotates through QUERIES by time of day)
    python news.py --test    # offline self-check, no API call

One run = one SerpApi search. The GitHub Actions workflow runs it every 3 hours = 8/day, ~248/month
(free plan: 250/month). Key: SERPAPI_KEY secret on GitHub, or serpapi_key.txt locally (serpapi.com > Api Key).
"""
import datetime, json, os, sqlite3, sys, urllib.parse, urllib.request
from pathlib import Path
from fetch import now_utc, stamp

HERE = Path(__file__).parent
# 8 runs/day at 0,3,...,21h -> each query runs twice a day
QUERIES = ["Auburn football", "Auburn football recruiting", "Auburn football transfer portal", "Auburn Tigers commit"]


def rows(resp, query, now):
    """SerpApi news_results -> news rows (new articles only matter; link is the key)."""
    out = []
    for r in resp.get("news_results", []):
        src = r.get("source")
        out.append({"link": r["link"], "title": r.get("title"), "snippet": r.get("snippet"),
                    "source": src.get("name") if isinstance(src, dict) else src,
                    "published": r.get("published_at") or r.get("iso_date") or now, "query": query, "seen": now})
    return out


def main(argv):
    if "--test" in argv:
        return test()
    key = (os.environ.get("SERPAPI_KEY") or (HERE / "serpapi_key.txt").read_text()).strip()
    now = now_utc()  # new articles' `seen` = this run's "updated" time, so the page can count what this run added
    query = QUERIES[datetime.datetime.now().hour // 3 % len(QUERIES)]
    # tbs=qdr:d -> past 24 hours only, so each run is about fresh news
    url = "https://serpapi.com/search.json?" + urllib.parse.urlencode(
        {"engine": "google", "tbm": "nws", "tbs": "qdr:d", "q": query, "api_key": key})
    with urllib.request.urlopen(url, timeout=60) as r:
        found = rows(json.load(r), query, now)
    db = sqlite3.connect(HERE / "auburn.db")
    db.execute("""CREATE TABLE IF NOT EXISTS news (link TEXT PRIMARY KEY, title TEXT, snippet TEXT, source TEXT,
                  published TEXT, query TEXT, seen TEXT)""")
    before = db.total_changes
    db.executemany("INSERT OR IGNORE INTO news VALUES (:link, :title, :snippet, :source, :published, :query, :seen)", found)
    new = db.total_changes - before
    stamp(db, "news", now)
    db.commit()
    print(f"news: '{query}' -> {len(found)} results, {new} new")


def test():
    resp = {"news_results": [{"link": "u1", "title": "T", "source": "AL.com", "published_at": "2026-12-02 11:00:00 UTC"},
                             {"link": "u2", "title": "T2", "source": {"name": "247Sports"}}]}
    got = rows(resp, "q", "NOW")
    assert [(r["link"], r["source"], r["published"]) for r in got] == [
        ("u1", "AL.com", "2026-12-02 11:00:00 UTC"), ("u2", "247Sports", "NOW")]
    assert rows({}, "q", "NOW") == []
    print("self-check ok")


if __name__ == "__main__":
    main(sys.argv[1:])
