#!/usr/bin/env python3
"""Daily adoption snapshot for GitHub and Hugging Face.

Reads config.json, pulls public numbers, appends today's snapshot to
data/history.csv and rewrites REPORT.md with 7- and 30-day changes.
Optionally emails a weekly summary through Resend.

Standard library only. Usage:
  python3 track.py              # snapshot + report (+ email on Mondays, if set up)
  python3 track.py --report     # rebuild REPORT.md from history only, no network
  python3 track.py --email      # also send the email today, whatever the day

Environment (all optional):
  GITHUB_TOKEN       raises GitHub's rate limit (the workflow passes it in)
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
            last = e
            if e.code in (401, 403, 404):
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


def github_rows(cfg, today, get=None):
    get = get or http_get
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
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
    ("Hugging Face downloads, last 30 days (models)", lambda k: k[1] == "model" and k[3] == "downloads_30d"),
    ("Hugging Face downloads, all time (models)", lambda k: k[1] == "model" and k[3] == "downloads_all_time"),
    ("Hugging Face downloads, all time (datasets)", lambda k: k[1] == "dataset" and k[3] == "downloads_all_time"),
    ("Hugging Face likes (models, datasets, spaces)", lambda k: k[0] == "huggingface" and k[3] == "likes"),
]


def summarize(history, today=None):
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
            "days": len(snaps)}


def render_report(s):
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
    lines += ["", "Raw data: [data/history.csv](data/history.csv), one row per day, item and number.", ""]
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
    if not args.report:
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        new, errors = [], []
        for label, fn in (("GitHub", github_rows), ("Hugging Face", huggingface_rows)):
            try:
                got = fn(cfg, today)
                new += got
                print(f"{label}: {len(got)} numbers")
            except Exception as e:  # keep the other source's numbers
                errors.append(f"{label}: {e}")
                print(f"{label}: FAILED ({e})", file=sys.stderr)
        if not new:
            sys.exit("Nothing fetched, history left unchanged.")
        history = merge(history, new, today)
        save_history(history)
    summary = summarize(history)
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write(render_report(summary))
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
