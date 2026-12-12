#!/usr/bin/env python3
"""Daily adoption snapshot for GitHub and Hugging Face.

Reads config.json, pulls public numbers, appends today's snapshot to
data/history.csv and rewrites REPORT.md with 7- and 30-day changes.
If config.json lists peers, it also saves their totals and compares
Sentient's growth with theirs at the end of REPORT.md. If it lists
launches, the report also shows stars gained before and after each one,
from GitHub's daily star history, and the repos in star_history_repos get
their full star history saved to data/star_history.csv for charts.
Optionally emails a weekly summary through Resend.

Standard library only. Usage:
  python3 track.py              # snapshot + report (+ email on Mondays, if set up)
  python3 track.py --report     # rebuild REPORT.md from history only, no network
  python3 track.py --email      # also send the email today, whatever the day

Environment (all optional):
  GITHUB_TOKEN       raises GitHub's rate limit (the workflow passes it in)
  STAR_HISTORY_TOKEN a personal access token for star history, if GITHUB_TOKEN is refused
  HF_TOKEN           only needed for private Hugging Face repos
  RESEND_API_KEY, REPORT_EMAIL_TO, REPORT_EMAIL_FROM   turn on the weekly email
"""
import argparse
import csv
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "config.json")
HISTORY = os.path.join(HERE, "data", "history.csv")
REPORT = os.path.join(HERE, "REPORT.md")
FIELDS = ["date", "source", "kind", "name", "metric", "value"]
USER_AGENT = "adoption-tracker/1.0"


# ------------------------------------------------------------------ fetching

def http_get(url, headers=None):
    """GET a URL and return (parsed JSON, Link header). Retries twice."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8")), resp.headers.get("Link", "")
        except urllib.error.HTTPError as e:
            try:  # keep GitHub's own explanation for the report
                e.detail = json.loads(e.read().decode("utf-8")).get("message", "")
            except Exception:
                e.detail = ""
            last = e
            if e.code in (401, 403, 404, 410, 422):
                raise
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
        time.sleep(2 * (attempt + 1))
    raise last


def next_link(link_header):
    m = re.search(r'<([^>]+)>;\s*rel="next"', link_header or "")
    return m.group(1) if m else None


def get_all(url, headers=None, get=None):
    """Follow rel="next" pages and return one list."""
    get = get or http_get
    out = []
    while url:
        data, link = get(url, headers)
        if isinstance(data, list):
            out.extend(data)
        else:
            out.append(data)
        url = next_link(link)
    return out


def github_headers():
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    return headers


def github_rows(cfg, today, get=None):
    get = get or http_get
    headers = github_headers()
    rows, seen = [], set()

    def add_repo(r):
        name = r["full_name"]
        if name in seen:
            return
        seen.add(name)
        for metric, key in (("stars", "stargazers_count"), ("forks", "forks_count"),
                            ("open_issues_and_prs", "open_issues_count")):
            rows.append([today, "github", "repo", name, metric, int(r.get(key) or 0)])

    for org in cfg.get("github_orgs", []):
        info, _ = get(f"https://api.github.com/orgs/{org}", headers)
        rows.append([today, "github", "org", org, "followers", int(info.get("followers") or 0)])
        repos = get_all(f"https://api.github.com/orgs/{org}/repos?type=public&per_page=100", headers, get)
        for r in repos:
            if r.get("private") or (r.get("fork") and not cfg.get("include_forks")):
                continue
            add_repo(r)
    for full in cfg.get("github_extra_repos", []):
        r, _ = get(f"https://api.github.com/repos/{full}", headers)
        add_repo(r)
    return rows


HF_KINDS = (
    ("model", "models", ["downloads", "downloadsAllTime", "likes"]),
    ("dataset", "datasets", ["downloads", "downloadsAllTime", "likes"]),
    ("space", "spaces", ["likes"]),
)
HF_METRIC = {"downloads": "downloads_30d", "downloadsAllTime": "downloads_all_time", "likes": "likes"}


def huggingface_rows(cfg, today, get=None):
    get = get or http_get
    headers = {}
    if os.environ.get("HF_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["HF_TOKEN"]
    rows = []
    for author in cfg.get("huggingface_authors", []):
        for kind, path, fields in HF_KINDS:
            q = [("author", author), ("limit", "1000")] + [("expand[]", f) for f in fields]
            url = f"https://huggingface.co/api/{path}?" + urllib.parse.urlencode(q)
            for item in get_all(url, headers, get):
                name = item.get("id") or item.get("modelId")
                if not name or item.get("private"):
                    continue
                for f in fields:
                    if item.get(f) is not None:
                        rows.append([today, "huggingface", kind, name, HF_METRIC[f], int(item[f])])
    return rows


# --------------------------------------------------------------------- peers
#
# Peers go in the same history file with source "peer", so they never count
# towards Sentient's own totals:
#   peer, org,  <peer name>,  github_stars, github_forks, github_followers, github_repos,
#                             hf_downloads_all_time, hf_downloads_30d, hf_likes, hf_items
#   peer, repo, <owner/name>, stars, forks

def org_totals(items):
    """Org-level totals from (source, kind, name, metric, value) items.

    Used for Sentient and for every peer, so both are counted the same way:
    public repos (no forks unless include_forks), and Hugging Face downloads
    from models and datasets.
    """
    items = [i for i in items if i[0] in ("github", "huggingface")]

    def total(source, kinds, metric):
        return sum(v for s, k, _, m, v in items if s == source and k in kinds and m == metric)

    out = {}
    if any(i[0] == "github" for i in items):
        out["github_stars"] = total("github", ("repo",), "stars")
        out["github_forks"] = total("github", ("repo",), "forks")
        out["github_followers"] = total("github", ("org",), "followers")
        out["github_repos"] = len({n for s, k, n, _, _ in items if s == "github" and k == "repo"})
    if any(i[0] == "huggingface" for i in items):
        out["hf_downloads_all_time"] = total("huggingface", ("model", "dataset"), "downloads_all_time")
        out["hf_downloads_30d"] = total("huggingface", ("model", "dataset"), "downloads_30d")
        out["hf_likes"] = total("huggingface", ("model", "dataset", "space"), "likes")
        out["hf_items"] = len({(k, n) for s, k, n, _, _ in items if s == "huggingface"})
    return out


def describe_error(e):
    if isinstance(e, urllib.error.HTTPError):
        detail = (getattr(e, "detail", "") or "").strip()
        if e.code == 404:
            return "not found (404); check the name in config.json"
        if e.code in (403, 429) and "rate limit" in detail.lower():
            return f"refused ({e.code}) by GitHub's rate limit; it should work on the next run"
        said = f': GitHub said "{detail}"' if detail else ""
        return f"refused ({e.code}){said}" if e.code in (401, 403) else f"failed (HTTP {e.code}){said}"
    return f"failed ({e or e.__class__.__name__})"


def peer_rows(cfg, today, get=None):
    """Totals for each peer, and stars and forks for each repo in peer_repo_groups.

    Returns (rows, notes). A peer or repo that can't be fetched goes in notes and
    is skipped, so one wrong name never stops the others or fails the run.
    """
    get = get or http_get
    rows, notes = [], []
    for peer in cfg.get("peers", []):
        name = peer["name"]
        sub = {"github_orgs": peer.get("github_orgs", []), "github_extra_repos": peer.get("github_repos", []),
               "include_forks": peer.get("include_forks", cfg.get("include_forks", False)),
               "huggingface_authors": peer.get("huggingface_authors", [])}
        got = []
        if sub["github_orgs"] or sub["github_extra_repos"]:
            try:
                got += github_rows(sub, today, get)
            except Exception as e:
                notes.append(f"{name}: GitHub {describe_error(e)}.")
        if sub["huggingface_authors"]:
            try:
                hf = huggingface_rows(sub, today, get)
                got += hf
                if not hf:
                    notes.append(f"{name}: nothing public on Hugging Face under "
                                 f"{', '.join(sub['huggingface_authors'])}; check the name in config.json.")
            except Exception as e:
                notes.append(f"{name}: Hugging Face {describe_error(e)}.")
        for metric, value in org_totals([tuple(r[1:]) for r in got]).items():
            rows.append([today, "peer", "org", name, metric, value])

    seen = set()
    for group in cfg.get("peer_repo_groups", []):
        for full in group.get("ours", []) + group.get("theirs", []):
            if full in seen:
                continue
            seen.add(full)
            try:
                r, _ = get(f"https://api.github.com/repos/{full}", github_headers())
            except Exception as e:
                notes.append(f"{full}: {describe_error(e)}.")
                continue
            for metric, key in (("stars", "stargazers_count"), ("forks", "forks_count")):
                rows.append([today, "peer", "repo", full, metric, int(r.get(key) or 0)])
    return rows, notes


# ------------------------------------------------------------------ launches
#
# GitHub's star history endpoint gives the stars each public repo gained on
# every day since it was created, so stars before and after a launch can be
# counted even for launches before the tracker started. (Since June 2026 the
# older list of stargazers only answers a repo's own admins and collaborators.)

STAR_HISTORY_PAGE = 30    # weeks per page, the most the endpoint returns
STAR_HISTORY_PAGES = 100  # the endpoint's page limit


def star_headers():
    """GitHub headers for star history: STAR_HISTORY_TOKEN if set, else GITHUB_TOKEN."""
    headers = github_headers()
    if os.environ.get("STAR_HISTORY_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["STAR_HISTORY_TOKEN"]
    return headers


def star_history(full, today=None, get=None):
    """Stars `full` gained each day, oldest first, as [("YYYY-MM-DD", n)]. Days after `today` are dropped."""
    get = get or http_get
    by_day = {}
    for page in range(1, STAR_HISTORY_PAGES + 1):
        weeks, _ = get(f"https://api.github.com/repos/{full}/stargazers/history"
                       f"?per_page={STAR_HISTORY_PAGE}&page={page}", star_headers())
        if not weeks:
            break
        for w in weeks:   # newest week first; each week starts on a Sunday (UTC)
            start = dt.datetime.fromtimestamp(int(w["week"]), dt.timezone.utc).date()
            for i, n in enumerate(w.get("days") or []):
                by_day[(start + dt.timedelta(days=i)).isoformat()] = int(n or 0)
        if len(weeks) < STAR_HISTORY_PAGE:
            break
    return sorted((d, n) for d, n in by_day.items() if not today or d <= today)


def launch_repos(launch, own_repos):
    repos = launch.get("repos", "all")
    return sorted(own_repos) if repos == "all" else list(repos)


def fetch_star_histories(repos, today, get=None):
    """{repo: [(date, n)]} for each repo, plus notes for any that failed."""
    series, notes = {}, []
    for full in sorted(set(repos)):
        try:
            series[full] = star_history(full, today, get)
        except Exception as e:
            notes.append(f"{full}: star history {describe_error(e)}.")
    return series, notes


def star_history_repos(cfg, own_repos):
    """Every repo a launch names, plus the repos to save for charts."""
    wanted = {r for la in cfg.get("launches", []) for r in launch_repos(la, own_repos)}
    return sorted(wanted | set(cfg.get("star_history_repos", [])))


def summarize_launches(cfg, series, own_repos, today):
    """Stars gained in the 7 and 30 days before and after each launch, newest launch first."""
    t = dt.date.fromisoformat(today)
    out = []
    for la in sorted(cfg.get("launches", []), key=lambda la: la["date"], reverse=True):
        d = dt.date.fromisoformat(la["date"])
        repos = launch_repos(la, own_repos)
        days = [(dt.date.fromisoformat(x), n) for r in repos if r in series for x, n in series[r]]
        row = {"date": la["date"], "name": la["name"], "all": la.get("repos", "all") == "all",
               "repos": repos, "missing": [r for r in repos if r not in series], "future": d > t}
        for k in (7, 30):
            days_after = max(0, min(k, (t - d).days + 1))
            row[f"before{k}"] = sum(n for x, n in days if d - dt.timedelta(days=k) <= x < d)
            row[f"after{k}"] = sum(n for x, n in days if d <= x < d + dt.timedelta(days=days_after))
            row[f"days_after{k}"] = days_after
        out.append(row)
    return out


STAR_HISTORY_CSV = os.path.join(HERE, "data", "star_history.csv")


def save_star_history(series, repos, path=STAR_HISTORY_CSV):
    """Write one row per repo per day: stars gained that day and the running total."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["repo", "date", "new_stars", "total_stars"])
        for full in repos:
            total = 0
            for d, n in series.get(full, []):
                total += n
                w.writerow([full, d, n, total])


def fmt_rate_change(before, after, days_before, days_after):
    """After-launch daily rate compared with the daily rate before, like 3.2×."""
    if days_after <= 0:
        return "—"
    if before == 0:
        return "new" if after else "—"
    return f"{(after / days_after) / (before / days_before):.1f}×"


def render_launches(launches, notes=None):
    lines = ["", "## Launches", "",
             "Stars gained in the days before and after each launch, from GitHub's daily star counts, so they go "
             "back before the tracker started. \"Daily rate\" compares stars per day after the launch with stars "
             "per day before it, so a launch that's only a few days old still compares fairly.", "",
             "| Date | Launch | Repos | Stars, 7 days before | Stars, 7 days after | Daily rate, 7 days "
             "| Stars, 30 days before | Stars, 30 days after | Daily rate, 30 days |",
             "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for r in launches:
        if r["future"]:
            continue
        repos = "All repos" if r["all"] else ", ".join(x.split("/", 1)[-1] for x in r["repos"])
        cells = []
        for n in (7, 30):
            after = fmt(r[f"after{n}"])
            if r[f"days_after{n}"] < n:
                after += f" ({r[f'days_after{n}']} of {n} days so far)"
            cells += [fmt(r[f"before{n}"]), after,
                      fmt_rate_change(r[f"before{n}"], r[f"after{n}"], n, r[f"days_after{n}"])]
        lines.append(f"| {r['date']} | {r['name']} | {repos} | " + " | ".join(cells) + " |")
    missing = sorted({m for r in launches for m in r["missing"]})
    notes = list(notes or [])
    if missing and not notes:
        notes = [f"{m}: no star history this run." for m in missing]
    if notes:
        lines += ["", "Star history couldn't be fetched for some repos, so their launches are undercounted:", ""]
        lines += [f"- {n}" for n in notes]
    return lines


# ------------------------------------------------------------------- history

def load_history(path=HISTORY):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [[r["date"], r["source"], r["kind"], r["name"], r["metric"], int(float(r["value"]))]
                for r in csv.DictReader(f)]


def save_history(rows, path=HISTORY):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rows = sorted(rows, key=lambda r: (r[0], r[1], r[2], r[3], r[4]))
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        w.writerows(rows)


def merge(history, new_rows, today):
    """Replace today's earlier numbers from the same sources with the new ones.

    A source that failed today keeps whatever an earlier run today saved for it.
    """
    sources = {r[1] for r in new_rows}
    return [r for r in history if not (r[0] == today and r[1] in sources)] + new_rows


# -------------------------------------------------------------------- report

def snapshots(history):
    """{date: {(source, kind, name, metric): value}}"""
    snaps = {}
    for date, source, kind, name, metric, value in history:
        snaps.setdefault(date, {})[(source, kind, name, metric)] = value
    return snaps


def baseline_date(dates, today, days):
    """The latest snapshot at least `days` before today, or None."""
    cutoff = (dt.date.fromisoformat(today) - dt.timedelta(days=days)).isoformat()
    earlier = [d for d in dates if d <= cutoff]
    return max(earlier) if earlier else None


def fmt(n):
    return "—" if n is None else f"{n:,}"


def fmt_delta(now, then):
    if now is None or then is None:
        return "—"
    d = now - then
    return f"+{d:,}" if d > 0 else (f"{d:,}" if d < 0 else "0")


TOTALS = [
    ("GitHub stars, all repos", lambda k: k[0] == "github" and k[3] == "stars"),
    ("GitHub forks, all repos", lambda k: k[0] == "github" and k[3] == "forks"),
    ("GitHub org followers", lambda k: k[0] == "github" and k[3] == "followers"),
    ("Hugging Face downloads, last 30 days (models)",
     lambda k: k[0] == "huggingface" and k[1] == "model" and k[3] == "downloads_30d"),
    ("Hugging Face downloads, all time (models)",
     lambda k: k[0] == "huggingface" and k[1] == "model" and k[3] == "downloads_all_time"),
    ("Hugging Face downloads, all time (datasets)",
     lambda k: k[0] == "huggingface" and k[1] == "dataset" and k[3] == "downloads_all_time"),
    ("Hugging Face likes (models, datasets, spaces)", lambda k: k[0] == "huggingface" and k[3] == "likes"),
]


def growth(now, then):
    """Change as a share of the starting value, or None."""
    if now is None or not then:
        return None
    return (now - then) / then


def fmt_growth(now, then):
    g = growth(now, then)
    if g is None:
        return "—"
    pct = round(g * 100, 1)
    return "0.0%" if pct == 0 else f"{pct:+.1f}%"


def ordinal(n):
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def value_on_or_before(snaps, date, value):
    """value(snapshot) from the latest snapshot on or before `date` that has it."""
    if not date:
        return None
    for d in sorted((d for d in snaps if d <= date), reverse=True):
        v = value(snaps[d])
        if v is not None:
            return v
    return None


PEER_ORG_METRICS = ("github_stars", "github_forks", "github_followers", "hf_downloads_all_time", "hf_likes")


def summarize_peers(snaps, today, d7, d30, cfg):
    """Sentient next to each peer, and each peer repo group, with 7- and 30-day changes."""
    peers, groups = cfg.get("peers", []), cfg.get("peer_repo_groups", [])
    if not (peers or groups):
        return None

    def self_totals(snap):
        return org_totals([k + (v,) for k, v in snap.items()])

    def peer_totals(name):
        return lambda snap: {k[3]: v for k, v in snap.items() if k[0] == "peer" and k[1] == "org" and k[2] == name}

    orgs = []
    for name, is_self, totals in ([(cfg.get("name", "Sentient"), True, self_totals)] +
                                  [(p["name"], False, peer_totals(p["name"])) for p in peers]):
        row = {"name": name, "self": is_self}
        for m in PEER_ORG_METRICS:
            def value(snap, m=m):
                return totals(snap).get(m)
            row[m] = (value(snaps[today]), value_on_or_before(snaps, d7, value), value_on_or_before(snaps, d30, value))
        orgs.append(row)

    out_groups = []
    for g in groups:
        ours = g.get("ours", [])
        repos = []
        for full in ours + [r for r in g.get("theirs", []) if r not in ours]:
            # Our own repos are also in the main GitHub rows, which go back further.
            def value(snap, full=full, metric="stars"):
                v = snap.get(("peer", "repo", full, metric))
                return v if v is not None else snap.get(("github", "repo", full, metric))
            repos.append({"name": full, "ours": full in ours,
                          "stars": (value(snaps[today]), value_on_or_before(snaps, d7, value),
                                    value_on_or_before(snaps, d30, value)),
                          "forks": value(snaps[today], metric="forks")})
        out_groups.append({"title": g.get("title", "Repos"), "repos": repos})
    return {"self_name": cfg.get("name", "Sentient"), "orgs": orgs, "groups": out_groups}


def summarize(history, today=None, cfg=None):
    snaps = snapshots(history)
    if not snaps:
        return None
    today = today or max(snaps)
    now = snaps[today]
    d7, d30 = baseline_date(snaps, today, 7), baseline_date(snaps, today, 30)
    s7, s30 = snaps.get(d7, {}), snaps.get(d30, {})

    def total(snap, pred):
        vals = [v for k, v in snap.items() if pred(k)]
        return sum(vals) if vals else None

    totals = []
    for label, pred in TOTALS:
        n = total(now, pred)
        if n is None:
            continue
        totals.append((label, n, total(s7, pred) if d7 else None, total(s30, pred) if d30 else None))

    def item(key):
        return now.get(key), (s7.get(key) if d7 else None), (s30.get(key) if d30 else None)

    repos = sorted({k[2] for k in now if k[0] == "github" and k[1] == "repo"})
    gh = []
    for name in repos:
        stars, s_7, s_30 = item(("github", "repo", name, "stars"))
        gh.append({"name": name, "stars": stars, "d7": fmt_delta(stars, s_7), "d30": fmt_delta(stars, s_30),
                   "forks": now.get(("github", "repo", name, "forks")),
                   "issues": now.get(("github", "repo", name, "open_issues_and_prs"))})
    gh.sort(key=lambda r: -(r["stars"] or 0))

    hf = []
    for kind in ("model", "dataset", "space"):
        for name in sorted({k[2] for k in now if k[0] == "huggingface" and k[1] == kind}):
            all_now, all_7, all_30 = item(("huggingface", kind, name, "downloads_all_time"))
            hf.append({"name": name, "kind": kind,
                       "d30_downloads": now.get(("huggingface", kind, name, "downloads_30d")),
                       "all_time": all_now, "d7": fmt_delta(all_now, all_7), "d30": fmt_delta(all_now, all_30),
                       "likes": now.get(("huggingface", kind, name, "likes"))})
    hf.sort(key=lambda r: ({"model": 0, "dataset": 1, "space": 2}[r["kind"]], -(r["all_time"] or 0), -(r["likes"] or 0)))
    return {"today": today, "d7": d7, "d30": d30, "totals": totals, "github": gh, "huggingface": hf,
            "days": len(snaps), "peers": summarize_peers(snaps, today, d7, d30, cfg or {})}


def rank_by_growth(rows, values):
    """Rows sorted by 7-day growth (largest first); rows without it go last, biggest first."""
    def key(r):
        now, then = values(r)[:2]
        g = growth(now, then)
        return (g is None, -(g or 0), -(now or 0))
    return sorted(rows, key=key)


def standing(p, metric):
    """(Sentient's place, number of orgs) by 7-day growth, or None if it can't be worked out yet."""
    ranked = [r for r in p["orgs"] if growth(*r[metric][:2]) is not None]
    me = [i for i, r in enumerate(rank_by_growth(ranked, lambda r: r[metric]), 1) if r["self"]]
    return (me[0], len(ranked)) if me and len(ranked) > 1 else None


def render_peers(p, notes=None):
    me = p["self_name"]
    lines = ["", "## Compared with peers", "",
             "Growth is each change as a share of where it started, so big and small orgs compare fairly. "
             f"Peers are counted the same way as {me}: public repos without forks, and downloads from "
             "Hugging Face models and datasets.", ""]
    places = []
    for metric, label in (("github_stars", "GitHub star growth"), ("hf_downloads_all_time", "Hugging Face download growth")):
        st = standing(p, metric)
        if st:
            places.append(f"**{ordinal(st[0])} of {st[1]}** for {label}")
    if places:
        lines += [f"Over the last 7 days, {me} ranks " + " and ".join(places) + ".", ""]
    else:
        lines += ["Growth columns fill in once there are 7 days of peer history.", ""]

    def org_cell(r):
        return f"**{r['name']}**" if r["self"] else r["name"]

    gh = [r for r in p["orgs"] if r["github_stars"][0] is not None]
    if gh:
        lines += ["### GitHub", "",
                  "| Org | Stars | Stars, 7 days | Growth, 7 days | Stars, 30 days | Growth, 30 days | Org followers |",
                  "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for r in rank_by_growth(gh, lambda r: r["github_stars"]):
            n, n7, n30 = r["github_stars"]
            lines.append(f"| {org_cell(r)} | {fmt(n)} | {fmt_delta(n, n7)} | {fmt_growth(n, n7)} "
                         f"| {fmt_delta(n, n30)} | {fmt_growth(n, n30)} | {fmt(r['github_followers'][0])} |")
        lines.append("")
    hf = [r for r in p["orgs"] if r["hf_downloads_all_time"][0] is not None]
    if hf:
        lines += ["### Hugging Face", "",
                  "| Org | Downloads, all time | All time, 7 days | Growth, 7 days | All time, 30 days | Growth, 30 days | Likes |",
                  "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for r in rank_by_growth(hf, lambda r: r["hf_downloads_all_time"]):
            n, n7, n30 = r["hf_downloads_all_time"]
            lines.append(f"| {org_cell(r)} | {fmt(n)} | {fmt_delta(n, n7)} | {fmt_growth(n, n7)} "
                         f"| {fmt_delta(n, n30)} | {fmt_growth(n, n30)} | {fmt(r['hf_likes'][0])} |")
        lines.append("")
    for g in p["groups"]:
        if not g["repos"]:
            continue
        lines += [f"### {g['title']}", "",
                  "| Repo | Stars | Stars, 7 days | Growth, 7 days | Stars, 30 days | Growth, 30 days | Forks |",
                  "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for r in rank_by_growth(g["repos"], lambda r: r["stars"]):
            n, n7, n30 = r["stars"]
            label = f"**{r['name']}**" if r["ours"] else r["name"]
            lines.append(f"| [{label}](https://github.com/{r['name']}) | {fmt(n)} | {fmt_delta(n, n7)} "
                         f"| {fmt_growth(n, n7)} | {fmt_delta(n, n30)} | {fmt_growth(n, n30)} | {fmt(r['forks'])} |")
        lines.append("")
    if notes:
        lines += ["Some peer numbers couldn't be fetched today:", ""] + [f"- {n}" for n in notes] + [""]
    return lines[:-1] if lines[-1] == "" else lines


def render_report(s, notes=None, launches=None, launch_notes=None):
    if not s:
        return "# Adoption report\n\nNo data yet. Run the workflow once to take the first snapshot.\n"
    lines = ["# Adoption report", "",
             f"Updated {s['today']} (UTC) from {s['days']} daily snapshot{'s' if s['days'] != 1 else ''}. "
             f"Changes compare with the snapshot from 7 days ago ({s['d7'] or 'not yet available'}) "
             f"and 30 days ago ({s['d30'] or 'not yet available'}).", ""]
    if not s["d7"]:
        lines += ["Change columns fill in once there are 7 days of history.", ""]
    lines += ["## Totals", "", "| Metric | Now | Last 7 days | Last 30 days |", "| --- | ---: | ---: | ---: |"]
    for label, n, n7, n30 in s["totals"]:
        lines.append(f"| {label} | {fmt(n)} | {fmt_delta(n, n7)} | {fmt_delta(n, n30)} |")
    if s["github"]:
        lines += ["", "## GitHub repos", "", "| Repo | Stars | Stars, 7 days | Stars, 30 days | Forks | Open issues + PRs |",
                  "| --- | ---: | ---: | ---: | ---: | ---: |"]
        for r in s["github"]:
            lines.append(f"| [{r['name']}](https://github.com/{r['name']}) | {fmt(r['stars'])} | {r['d7']} | {r['d30']} "
                         f"| {fmt(r['forks'])} | {fmt(r['issues'])} |")
    if s["huggingface"]:
        lines += ["", "## Hugging Face", "",
                  "Downloads, all time grows every day. Downloads, last 30 days is Hugging Face's rolling count, "
                  "so it can go down.", "",
                  "| Name | Type | Downloads, last 30 days | Downloads, all time | All time, 7 days | All time, 30 days | Likes |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
        base = {"model": "https://huggingface.co/", "dataset": "https://huggingface.co/datasets/",
                "space": "https://huggingface.co/spaces/"}
        for r in s["huggingface"]:
            lines.append(f"| [{r['name']}]({base[r['kind']]}{r['name']}) | {r['kind']} | {fmt(r['d30_downloads'])} "
                         f"| {fmt(r['all_time'])} | {r['d7']} | {r['d30']} | {fmt(r['likes'])} |")
    raw = "Raw data: [data/history.csv](data/history.csv), one row per day, item and number."
    if launches:
        lines += render_launches(launches, launch_notes)
    if s.get("peers"):
        lines += render_peers(s["peers"], notes)
        raw += " Peer rows have `peer` in the source column."
    lines += ["", raw, ""]
    return "\n".join(lines)


# --------------------------------------------------------------------- email

def render_email(s):
    def table(head, rows):
        th = "".join(f'<th style="text-align:left;padding:4px 10px;border-bottom:1px solid #ddd">{html.escape(h)}</th>' for h in head)
        body = "".join("<tr>" + "".join(f'<td style="padding:4px 10px">{html.escape(str(c))}</td>' for c in r) + "</tr>"
                       for r in rows)
        return f'<table style="border-collapse:collapse;font:14px sans-serif">{"<tr>" + th + "</tr>"}{body}</table>'

    totals = [(label, fmt(n), fmt_delta(n, n7)) for label, n, n7, _ in s["totals"]]
    movers = [r for r in s["github"] if r["d7"] not in ("—", "0")][:5]
    parts = [f'<p style="font:14px sans-serif">Adoption for the week to {s["today"]}.</p>',
             table(["Metric", "Now", "Last 7 days"], totals)]
    if movers:
        parts += ['<p style="font:14px sans-serif;margin-top:16px">Repos that gained stars this week:</p>',
                  table(["Repo", "Stars", "Last 7 days"], [(r["name"], fmt(r["stars"]), r["d7"]) for r in movers])]
    p = s.get("peers")
    if p and p["orgs"]:
        rows = [(r["name"], fmt_growth(*r["github_stars"][:2]), fmt_growth(*r["hf_downloads_all_time"][:2]))
                for r in rank_by_growth(p["orgs"], lambda r: r["github_stars"])]
        parts += ['<p style="font:14px sans-serif;margin-top:16px">Growth this week compared with peers:</p>',
                  table(["Org", "GitHub stars", "Hugging Face downloads"], rows)]
    return "".join(parts)


def send_email(s, get_post=None):
    key, to, sender = (os.environ.get(k, "").strip() for k in ("RESEND_API_KEY", "REPORT_EMAIL_TO", "REPORT_EMAIL_FROM"))
    if not (key and to and sender):
        print("Email: skipped (RESEND_API_KEY, REPORT_EMAIL_TO and REPORT_EMAIL_FROM are not all set).")
        return False
    payload = {"from": sender, "to": [t.strip() for t in to.split(",") if t.strip()],
               "subject": f"Weekly adoption: GitHub & Hugging Face, {s['today']}", "html": render_email(s)}
    req = urllib.request.Request("https://api.resend.com/emails", data=json.dumps(payload).encode("utf-8"),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                          "User-Agent": USER_AGENT}, method="POST")
    if get_post:
        return get_post(req)
    with urllib.request.urlopen(req, timeout=30) as resp:
        print(f"Email: sent ({resp.status}).")
    return True


# ---------------------------------------------------------------------- main

def main(argv=None):
    p = argparse.ArgumentParser(description="Daily adoption snapshot for GitHub and Hugging Face.")
    p.add_argument("--report", action="store_true", help="rebuild REPORT.md from history only")
    p.add_argument("--email", action="store_true", help="send the weekly email today")
    args = p.parse_args(argv)

    history = load_history()
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    cfg, notes = {}, []
    if not args.report or os.path.exists(CONFIG):
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
    if not args.report:
        new, errors = [], []
        for label, fn in (("GitHub", github_rows), ("Hugging Face", huggingface_rows)):
            try:
                got = fn(cfg, today)
                new += got
                print(f"{label}: {len(got)} numbers")
            except Exception as e:  # keep the other source's numbers
                errors.append(f"{label}: {e}")
                print(f"{label}: FAILED ({e})", file=sys.stderr)
        if cfg.get("peers") or cfg.get("peer_repo_groups"):
            try:  # peer problems are reported in REPORT.md but never fail the run
                got, notes = peer_rows(cfg, today)
                new += got
                print(f"Peers: {len(got)} numbers")
            except Exception as e:
                notes = [f"Peers: {describe_error(e)}."]
            for n in notes:
                print(f"Peers: {n}", file=sys.stderr)
        if not new:
            sys.exit("Nothing fetched, history left unchanged.")
        history = merge(history, new, today)
        save_history(history)
    summary = summarize(history, cfg=cfg)
    launches = launch_notes = None
    if summary and (cfg.get("launches") or cfg.get("star_history_repos")) and not args.report:
        try:  # like peers, star history problems are reported but never fail the run
            # Our repos, from the newest snapshot that has them.
            snap = snapshots(history)
            latest = max(d for d in snap if any(k[0] == "github" and k[1] == "repo" for k in snap[d]))
            own = sorted({k[2] for k in snap[latest] if k[0] == "github" and k[1] == "repo"})
            series, launch_notes = fetch_star_histories(star_history_repos(cfg, own), today)
            print(f"Star history: {len(series)} repos")
            if cfg.get("launches"):
                launches = summarize_launches(cfg, series, own, today)
            if cfg.get("star_history_repos"):
                save_star_history(series, cfg["star_history_repos"])
            for n in launch_notes:
                print(f"Star history: {n}", file=sys.stderr)
        except Exception as e:
            print(f"Star history: FAILED ({describe_error(e)})", file=sys.stderr)
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write(render_report(summary, notes, launches, launch_notes))
    print(f"Report: {REPORT}")
    if summary and (args.email or dt.date.fromisoformat(summary["today"]).weekday() == 0):
        try:
            send_email(summary)
        except Exception as e:
            print(f"Email: FAILED ({e})", file=sys.stderr)
    if not args.report and errors:
        sys.exit("Finished with errors: " + "; ".join(errors))


if __name__ == "__main__":
    main()
