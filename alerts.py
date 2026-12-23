#!/usr/bin/env python3
"""Competitor launch alerts.

Runs after track.py. Looks for two things among the peers in config.json:
  - jumps: a repo or model that gained far more in a day than it usually does
  - new releases: a repo, model or dataset a peer org published in the last few days
Saves what it finds to data/alerts.csv and rewrites ALERTS.md. For each alert it
looks up clues to the cause: recent GitHub releases and Hacker News stories.

Repos in peer_repo_groups are read from data/history.csv, which track.py fills.
The peer orgs' other repos, models and datasets are saved in data/competitors.csv.

Standard library only. Usage:
  python3 alerts.py             # fetch, check, save
  python3 alerts.py --replay    # print the jumps already in the saved data; no network, saves nothing
"""
import argparse
import collections
import csv
import datetime as dt
import json
import os
import statistics
import sys
import urllib.parse

import track

ITEMS = os.path.join(track.HERE, "data", "competitors.csv")
ALERTS = os.path.join(track.HERE, "data", "alerts.csv")
REPORT = os.path.join(track.HERE, "ALERTS.md")
ITEM_FIELDS = ["date", "kind", "name", "metric", "value"]
ALERT_FIELDS = ["date", "type", "kind", "name", "metric", "gain", "typical", "total", "link", "clues"]

# Change any of these by adding an "alerts" section to config.json with the same names.
DEFAULTS = {
    "times_typical": 3,          # a jump is at least this many times the usual daily gain...
    "min_gain": {"stars": 25, "likes": 20, "downloads": 5000},   # ...and at least this big
    "baseline_days": 14,         # the usual gain is the median of up to this many earlier days
    "min_baseline_days": 5,      # no jump alerts until an item has this many earlier days
    "new_days": 3,               # a release counts as new for this many days
    "keep_days": 21,             # days kept in data/competitors.csv
    "report_days": 30,           # days shown in ALERTS.md
}


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_csv(path, fields, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fields, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def days_between(a, b):
    return (dt.date.fromisoformat(b[:10]) - dt.date.fromisoformat(a[:10])).days


def link_for(kind, name):
    return {"repo": "https://github.com/", "model": "https://huggingface.co/",
            "dataset": "https://huggingface.co/datasets/"}[kind] + name


def fetch_items(cfg, get=None):
    """Every public repo, model and dataset of each peer: ([{kind, name, created, values}], notes)."""
    get = get or track.http_get
    items, notes = [], []
    for peer in cfg.get("peers", []):
        for org in peer.get("github_orgs", []):
            try:
                for r in track.get_all(f"https://api.github.com/orgs/{org}/repos?type=public&per_page=100",
                                       track.github_headers(), get):
                    if not r.get("private") and not r.get("fork"):
                        items.append({"kind": "repo", "name": r["full_name"], "created": r.get("created_at") or "",
                                      "values": {"stars": int(r.get("stargazers_count") or 0)}})
            except Exception as e:
                notes.append(f"{org} on GitHub: {track.describe_error(e)}.")
        headers = {"Authorization": "Bearer " + os.environ["HF_TOKEN"]} if os.environ.get("HF_TOKEN") else {}
        for author in peer.get("huggingface_authors", []):
            for kind in ("model", "dataset"):
                q = [("author", author), ("limit", "1000")]
                q += [("expand[]", f) for f in ("downloadsAllTime", "likes", "createdAt")]
                try:
                    for m in track.get_all(f"https://huggingface.co/api/{kind}s?" + urllib.parse.urlencode(q),
                                           headers, get):
                        if m.get("id") and not m.get("private"):
                            values = {k: int(m[f]) for k, f in (("downloads", "downloadsAllTime"), ("likes", "likes"))
                                      if m.get(f) is not None}
                            items.append({"kind": kind, "name": m["id"], "created": m.get("createdAt") or "",
                                          "values": values})
                except Exception as e:
                    notes.append(f"{author} {kind}s on Hugging Face: {track.describe_error(e)}.")
    return items, notes


def build_series(cfg, history, saved):
    """{(kind, name, metric): {date: value}} for every competitor item, leaving out our own repos."""
    theirs = {r for g in cfg.get("peer_repo_groups", []) for r in g.get("theirs", [])}
    ours = {r for g in cfg.get("peer_repo_groups", []) for r in g.get("ours", [])}
    series = collections.defaultdict(dict)
    for r in saved:
        if r["name"] not in theirs | ours:   # these come from history.csv, which goes back further
            series[r["kind"], r["name"], r["metric"]][r["date"]] = int(r["value"])
    for r in history:
        if r["source"] == "peer" and r["kind"] == "repo" and r["metric"] == "stars" and r["name"] in theirs:
            series["repo", r["name"], "stars"][r["date"]] = int(r["value"])
    return series


def find_jumps(series, today, opts):
    out = []
    for (kind, name, metric), values in series.items():
        dates = sorted(d for d in values if d <= today)
        if not dates or dates[-1] != today:
            continue
        # Gain per day, so a missed day doesn't look like a jump.
        gains = [(values[b] - values[a]) / days_between(a, b) for a, b in zip(dates, dates[1:])]
        before = gains[:-1][-opts["baseline_days"]:]
        if len(before) < opts["min_baseline_days"]:
            continue
        typical = max(0, statistics.median(before))
        if gains[-1] >= opts["min_gain"][metric] and gains[-1] >= opts["times_typical"] * typical:
            out.append({"date": today, "type": "jump", "kind": kind, "name": name, "metric": metric,
                        "gain": round(gains[-1]), "typical": round(typical), "total": values[today],
                        "link": link_for(kind, name), "clues": ""})
    return sorted(out, key=lambda a: a["gain"] / max(1, a["typical"]), reverse=True)


def find_new(items, logged, today, opts):
    """Releases created in the last few days that weren't reported on an earlier day."""
    seen = {(a["kind"], a["name"]) for a in logged if a["type"] == "new" and a["date"] != today}
    out = []
    for i in items:
        if i["created"] and 0 <= days_between(i["created"], today) <= opts["new_days"] \
                and (i["kind"], i["name"]) not in seen:
            metric = "stars" if i["kind"] == "repo" else "likes"
            out.append({"date": today, "type": "new", "kind": i["kind"], "name": i["name"], "metric": metric,
                        "gain": "", "typical": "", "total": i["values"].get(metric, 0),
                        "link": link_for(i["kind"], i["name"]), "clues": f"Created {i['created'][:10]}"})
    return sorted(out, key=lambda a: a["total"], reverse=True)


def find_clues(alert, today, get=None):
    """What happened around the jump. These are leads to check, not a proven cause."""
    get = get or track.http_get
    clues = []
    if alert["kind"] == "repo":
        try:
            releases, _ = get(f"https://api.github.com/repos/{alert['name']}/releases?per_page=5",
                              track.github_headers())
            for r in releases:
                if r.get("published_at") and 0 <= days_between(r["published_at"], today) <= 7:
                    clues.append(f"Released {r.get('tag_name')} on {r['published_at'][:10]} {r.get('html_url')}")
                    break
        except Exception as e:
            print(f"Clues: {alert['name']} releases {track.describe_error(e)}", file=sys.stderr)
    since = int(dt.datetime.fromisoformat(today + "T00:00:00+00:00").timestamp()) - 7 * 86400
    q = urllib.parse.urlencode({"query": alert["name"], "tags": "story", "restrictSearchableAttributes": "url",
                                "numericFilters": f"created_at_i>{since}", "hitsPerPage": 20})
    try:
        found, _ = get("https://hn.algolia.com/api/v1/search?" + q)
        hits = [h for h in found.get("hits", []) if alert["name"].lower() in (h.get("url") or "").lower()]
        for h in sorted(hits, key=lambda h: h.get("points") or 0, reverse=True)[:2]:
            clues.append(f"Hacker News story with {h.get('points') or 0} points "
                         f"https://news.ycombinator.com/item?id={h['objectID']}")
    except Exception as e:
        print(f"Clues: {alert['name']} Hacker News {track.describe_error(e)}", file=sys.stderr)
    return "; ".join(clues)


def describe(a):
    if a["type"] == "new":
        return f"[{a['name']}]({a['link']}): new {a['kind']}, {int(a['total']):,} {a['metric']} so far. {a['clues']}."
    typical = int(a["typical"])
    usual = f"{int(a['gain']) / typical:.1f}× its usual {typical:,}" if typical else "it usually gains almost none"
    return (f"[{a['name']}]({a['link']}): +{int(a['gain']):,} {a['metric']} in a day, {usual}. "
            f"Now {int(a['total']):,}. Clues: {a['clues'] or 'none found on GitHub or Hacker News'}.")


def render(alerts, today, notes, opts):
    out = ["# Competitor launch alerts", "",
           f"Last checked {today}. A jump is a day with at least {opts['times_typical']}× the usual daily gain. "
           "Clues are leads to check, not proven causes.", ""]
    if not any(a["date"] == today for a in alerts):
        out += ["Nothing unusual today.", ""]
    recent = [a for a in alerts if 0 <= days_between(a["date"], today) < opts["report_days"]]
    for date in sorted({a["date"] for a in recent}, reverse=True):
        out += [f"## {date}", ""]
        for kind, title in (("jump", "Jumps"), ("new", "New releases")):
            rows = [a for a in recent if a["date"] == date and a["type"] == kind]
            if rows:
                out += [f"**{title}**", ""] + ["- " + describe(a) for a in rows] + [""]
    if notes:
        out += ["## Couldn't be checked today", ""] + [f"- {n}" for n in notes] + [""]
    return "\n".join(out)


def main(argv=None):
    p = argparse.ArgumentParser(description="Alerts for competitor launches.")
    p.add_argument("--replay", action="store_true", help="print the jumps in the saved data; saves nothing")
    args = p.parse_args(argv)
    with open(track.CONFIG, encoding="utf-8") as f:
        cfg = json.load(f)
    custom = cfg.get("alerts", {})
    opts = {**DEFAULTS, **custom, "min_gain": {**DEFAULTS["min_gain"], **custom.get("min_gain", {})}}
    history, saved = read_csv(track.HISTORY), read_csv(ITEMS)

    if args.replay:
        series = build_series(cfg, history, saved)
        for day in sorted({d for v in series.values() for d in v}):
            for a in find_jumps(series, day, opts):
                print(day, describe(a))
        return

    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    items, notes = fetch_items(cfg)
    print(f"Competitors: {len(items)} repos, models and datasets")
    for n in notes:
        print(f"Competitors: {n}", file=sys.stderr)
    saved = [r for r in saved if r["date"] != today and days_between(r["date"], today) < opts["keep_days"]]
    saved += [{"date": today, "kind": i["kind"], "name": i["name"], "metric": m, "value": v}
              for i in items for m, v in sorted(i["values"].items())]
    logged = [a for a in read_csv(ALERTS) if a["date"] != today]   # a second run replaces today's alerts
    jumps = find_jumps(build_series(cfg, history, saved), today, opts)
    for a in jumps:
        a["clues"] = find_clues(a, today)
    alerts = logged + jumps + find_new(items, logged, today, opts)
    write_csv(ITEMS, ITEM_FIELDS, saved)
    write_csv(ALERTS, ALERT_FIELDS, alerts)
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write(render(alerts, today, notes, opts))
    print(f"Alerts: {len(alerts) - len(logged)} today")
    if notes and not items:
        sys.exit("No competitor could be fetched.")


if __name__ == "__main__":
    main()
