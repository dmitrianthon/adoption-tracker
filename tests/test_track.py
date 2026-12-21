"""Tests for track.py on sample API responses (no network).

Run from the repo root: python3 -m unittest discover tests
"""
import datetime as dt
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import track  # noqa: E402

CFG = {"github_orgs": ["sentient-agi"], "github_extra_repos": [], "include_forks": False,
       "huggingface_authors": ["SentientAGI"]}

ORG = {"login": "sentient-agi", "followers": 950, "public_repos": 3}
REPOS_P1 = [
    {"full_name": "sentient-agi/EvoSkill", "stargazers_count": 1200, "forks_count": 90, "open_issues_count": 14,
     "fork": False, "private": False},
    {"full_name": "sentient-agi/fingerprinting", "stargazers_count": 300, "forks_count": 20, "open_issues_count": 3,
     "fork": False, "private": False},
]
REPOS_P2 = [
    {"full_name": "sentient-agi/forked-thing", "stargazers_count": 5, "forks_count": 0, "open_issues_count": 0,
     "fork": True, "private": False},
    {"full_name": "sentient-agi/ODS", "stargazers_count": 800, "forks_count": 60, "open_issues_count": 7,
     "fork": False, "private": False},
]
MODELS = [
    {"id": "SentientAGI/Dobby-Mini-8B", "downloads": 4000, "downloadsAllTime": 52000, "likes": 120},
    {"id": "SentientAGI/fingerprinted-llama", "downloads": 300, "downloadsAllTime": 900, "likes": 4},
]
DATASETS = [{"id": "SentientAGI/fp-bench", "downloads": 50, "downloadsAllTime": 400, "likes": 2}]
SPACES = [{"id": "SentientAGI/leaderboard", "likes": 33}]


def fake_get(bump=0):
    """A stand-in for track.http_get. `bump` adds to every count, to fake growth."""
    def b(items, keys):
        out = []
        for it in items:
            it = dict(it)
            for k in keys:
                if k in it:
                    it[k] += bump
            out.append(it)
        return out

    calls = []

    def get(url, headers=None):
        calls.append(url)
        u = urllib.parse.urlparse(url)
        if u.netloc == "api.github.com":
            if u.path == "/orgs/sentient-agi":
                return dict(ORG, followers=ORG["followers"] + bump), ""
            if u.path == "/orgs/sentient-agi/repos":
                if "page=2" in u.query:
                    return b(REPOS_P2, ["stargazers_count"]), ""
                return b(REPOS_P1, ["stargazers_count"]), \
                    '<https://api.github.com/orgs/sentient-agi/repos?type=public&per_page=100&page=2>; rel="next"'
        if u.netloc == "huggingface.co":
            q = urllib.parse.parse_qs(u.query)
            assert q["author"] == ["SentientAGI"], q
            if u.path == "/api/models":
                return b(MODELS, ["downloadsAllTime", "likes"]), ""
            if u.path == "/api/datasets":
                return b(DATASETS, ["downloadsAllTime"]), ""
            if u.path == "/api/spaces":
                return b(SPACES, ["likes"]), ""
        raise AssertionError("unexpected URL " + url)

    get.calls = calls
    return get


def day(n):
    return (dt.date(2026, 12, 1) + dt.timedelta(days=n)).isoformat()


class FetchTests(unittest.TestCase):
    def test_github_follows_pages_and_skips_forks(self):
        rows = track.github_rows(CFG, day(0), get=fake_get())
        names = {r[3] for r in rows if r[2] == "repo"}
        self.assertEqual(names, {"sentient-agi/EvoSkill", "sentient-agi/fingerprinting", "sentient-agi/ODS"})
        self.assertIn([day(0), "github", "org", "sentient-agi", "followers", 950], rows)
        self.assertIn([day(0), "github", "repo", "sentient-agi/EvoSkill", "stars", 1200], rows)

    def test_forks_included_when_asked(self):
        rows = track.github_rows(dict(CFG, include_forks=True), day(0), get=fake_get())
        self.assertIn("sentient-agi/forked-thing", {r[3] for r in rows})

    def test_huggingface_rows(self):
        get = fake_get()
        rows = track.huggingface_rows(CFG, day(0), get=get)
        self.assertIn([day(0), "huggingface", "model", "SentientAGI/Dobby-Mini-8B", "downloads_all_time", 52000], rows)
        self.assertIn([day(0), "huggingface", "model", "SentientAGI/Dobby-Mini-8B", "downloads_30d", 4000], rows)
        self.assertIn([day(0), "huggingface", "space", "SentientAGI/leaderboard", "likes", 33], rows)
        # Spaces have no downloads; the expand fields asked for match each kind.
        space_url = [u for u in get.calls if "/api/spaces" in u][0]
        self.assertNotIn("downloads", space_url)
        self.assertIn("expand%5B%5D=downloadsAllTime", [u for u in get.calls if "/api/models" in u][0])

    def test_next_link(self):
        self.assertEqual(track.next_link('<https://x/2>; rel="next", <https://x/9>; rel="last"'), "https://x/2")
        self.assertIsNone(track.next_link('<https://x/9>; rel="last"'))


class HistoryTests(unittest.TestCase):
    def build(self, days):
        history = []
        for n in range(days):
            get = fake_get(bump=n * 10)
            rows = track.github_rows(CFG, day(n), get=get) + track.huggingface_rows(CFG, day(n), get=get)
            history = track.merge(history, rows, day(n))
        return history

    def test_rerun_same_day_replaces(self):
        h = self.build(1)
        again = track.merge(h, track.github_rows(CFG, day(0), get=fake_get(bump=1)), day(0))
        stars = [r for r in again if r[3] == "sentient-agi/EvoSkill" and r[4] == "stars"]
        self.assertEqual(len(stars), 1)
        self.assertEqual(stars[0][5], 1201)
        # Hugging Face rows from the earlier run today are kept.
        self.assertTrue(any(r[1] == "huggingface" for r in again))

    def test_save_and_load_round_trip(self):
        h = self.build(2)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "data", "history.csv")
            track.save_history(h, path)
            self.assertEqual(sorted(track.load_history(path)), sorted(h))

    def test_first_day_report(self):
        s = track.summarize(self.build(1))
        self.assertIsNone(s["d7"])
        md = track.render_report(s)
        self.assertIn("Change columns fill in once there are 7 days of history.", md)
        self.assertIn("| GitHub stars, all repos | 2,300 | — | — |", md)

    def test_week_of_history(self):
        s = track.summarize(self.build(9))   # days 0..8, today = day 8
        self.assertEqual(s["today"], day(8))
        self.assertEqual(s["d7"], day(1))
        self.assertIsNone(s["d30"])
        totals = {label: (n, n7) for label, n, n7, _ in s["totals"]}
        # 3 repos each gained 10 stars a day for 7 days.
        self.assertEqual(totals["GitHub stars, all repos"], (2300 + 3 * 80, 2300 + 3 * 10))
        evo = [r for r in s["github"] if r["name"] == "sentient-agi/EvoSkill"][0]
        self.assertEqual(evo["d7"], "+70")
        self.assertEqual(s["github"][0]["name"], "sentient-agi/EvoSkill")   # sorted by stars
        md = track.render_report(s)
        self.assertIn("| [sentient-agi/EvoSkill](https://github.com/sentient-agi/EvoSkill) | 1,280 | +70 | — | 90 | 14 |", md)
        self.assertIn("(https://huggingface.co/spaces/SentientAGI/leaderboard)", md)
        self.assertIn("(https://huggingface.co/datasets/SentientAGI/fp-bench)", md)

    def test_gap_uses_latest_snapshot_before_cutoff(self):
        h = self.build(12)
        h = [r for r in h if r[0] not in (day(3), day(4))]   # two missed days
        s = track.summarize(h)                               # today = day 11, cutoff day 4
        self.assertEqual(s["d7"], day(2))

    def test_empty_history(self):
        self.assertIsNone(track.summarize([]))
        self.assertIn("No data yet", track.render_report(None))


PEER_CFG = dict(CFG, peers=[
    {"name": "Nous Research", "github_orgs": ["NousResearch"], "huggingface_authors": ["NousResearch"]},
    {"name": "Ghost Lab", "github_orgs": ["ghost-lab"], "huggingface_authors": ["Nobody"]},
], peer_repo_groups=[
    {"title": "Fingerprinting", "ours": ["sentient-agi/fingerprinting"],
     "theirs": ["LUMIA-Group/HuRef", "missing/repo"]},
])

NOUS_REPOS = [
    {"full_name": "NousResearch/hermes-agent", "stargazers_count": 9000, "forks_count": 700, "open_issues_count": 40,
     "fork": False, "private": False},
    {"full_name": "NousResearch/forked", "stargazers_count": 50, "forks_count": 1, "open_issues_count": 0,
     "fork": True, "private": False},
]
NOUS_MODELS = [{"id": "NousResearch/Hermes-4-14B", "downloads": 30000, "downloadsAllTime": 500000, "likes": 140}]


def peer_get(bump=0, peer_bump=0):
    """Sentient's fake responses plus peers. Sentient grows by `bump`, peers by `peer_bump`."""
    sentient = fake_get(bump)

    def not_found(url):
        return urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    def get(url, headers=None):
        u = urllib.parse.urlparse(url)
        q = urllib.parse.parse_qs(u.query)
        if u.netloc == "api.github.com":
            if u.path == "/orgs/NousResearch":
                return {"login": "NousResearch", "followers": 5000 + peer_bump}, ""
            if u.path == "/orgs/NousResearch/repos":
                return [dict(r, stargazers_count=r["stargazers_count"] + peer_bump) for r in NOUS_REPOS], ""
            if u.path.startswith("/orgs/ghost-lab"):
                raise not_found(url)
            if u.path == "/repos/sentient-agi/fingerprinting":
                return {"stargazers_count": 300 + bump, "forks_count": 20}, ""
            if u.path == "/repos/LUMIA-Group/HuRef":
                return {"stargazers_count": 100 + peer_bump, "forks_count": 9}, ""
            if u.path == "/repos/missing/repo":
                raise not_found(url)
        if u.netloc == "huggingface.co" and q.get("author") == ["NousResearch"]:
            if u.path == "/api/models":
                return [dict(m, downloadsAllTime=m["downloadsAllTime"] + peer_bump * 100) for m in NOUS_MODELS], ""
            return [], ""
        if u.netloc == "huggingface.co" and q.get("author") == ["Nobody"]:
            return [], ""
        return sentient(url, headers)

    return get


class PeerTests(unittest.TestCase):
    def build(self, days, bump=10, peer_bump=100):
        history = []
        for n in range(days):
            get = peer_get(bump=n * bump, peer_bump=n * peer_bump)
            rows = track.github_rows(PEER_CFG, day(n), get=get) + track.huggingface_rows(PEER_CFG, day(n), get=get)
            got, _ = track.peer_rows(PEER_CFG, day(n), get=get)
            history = track.merge(history, rows + got, day(n))
        return history

    def test_peer_rows(self):
        rows, notes = track.peer_rows(PEER_CFG, day(0), get=peer_get())
        self.assertIn([day(0), "peer", "org", "Nous Research", "github_stars", 9000], rows)   # fork skipped
        self.assertIn([day(0), "peer", "org", "Nous Research", "github_followers", 5000], rows)
        self.assertIn([day(0), "peer", "org", "Nous Research", "hf_downloads_all_time", 500000], rows)
        self.assertIn([day(0), "peer", "org", "Nous Research", "hf_likes", 140], rows)
        self.assertIn([day(0), "peer", "repo", "LUMIA-Group/HuRef", "stars", 100], rows)
        self.assertIn([day(0), "peer", "repo", "sentient-agi/fingerprinting", "stars", 300], rows)
        # Wrong names are noted, not fatal, and the rest still comes through.
        joined = " ".join(notes)
        self.assertIn("Ghost Lab: GitHub not found (404)", joined)
        self.assertIn("Ghost Lab: nothing public on Hugging Face under Nobody", joined)
        self.assertIn("missing/repo: not found (404)", joined)
        self.assertFalse(any(r[3] == "missing/repo" for r in rows))

    def test_org_totals_match_sentient_report(self):
        get = fake_get()
        rows = track.github_rows(CFG, day(0), get=get) + track.huggingface_rows(CFG, day(0), get=get)
        t = track.org_totals([tuple(r[1:]) for r in rows])
        self.assertEqual(t["github_stars"], 2300)
        self.assertEqual(t["github_followers"], 950)
        self.assertEqual(t["hf_downloads_all_time"], 52000 + 900 + 400)   # models + datasets
        self.assertEqual(t["hf_likes"], 120 + 4 + 2 + 33)

    def test_peers_never_count_towards_sentient(self):
        with_peers = track.summarize(self.build(9), cfg=PEER_CFG)
        without = track.summarize(HistoryTests.build(HistoryTests(), 9))
        self.assertEqual(with_peers["totals"], without["totals"])
        self.assertEqual(with_peers["github"], without["github"])
        self.assertEqual(with_peers["huggingface"], without["huggingface"])

    def test_first_day_peer_report(self):
        rows, notes = track.peer_rows(PEER_CFG, day(0), get=peer_get())
        s = track.summarize(self.build(1), cfg=PEER_CFG)
        md = track.render_report(s, notes)
        self.assertIn("## Compared with peers", md)
        self.assertIn("Growth columns fill in once there are 7 days of peer history.", md)
        self.assertIn("| **Sentient** | 2,300 | — | — | — | — | 950 |", md)
        self.assertIn("| Nous Research | 9,000 | — | — | — | — | 5,000 |", md)
        self.assertIn("- missing/repo: not found (404); check the name in config.json.", md)
        self.assertIn("Peer rows have `peer` in the source column.", md)

    def test_week_of_peer_history(self):
        # Sentient: 3 repos +10 stars a day from 2,300. Nous: 1 repo +100 a day from 9,000.
        s = track.summarize(self.build(9), cfg=PEER_CFG)
        p = s["peers"]
        me = [o for o in p["orgs"] if o["self"]][0]
        self.assertEqual(me["github_stars"][:2], (2300 + 3 * 80, 2300 + 3 * 10))
        md = track.render_report(s)
        # 7-day growth: Sentient 210 / 2,330 = +9.0%; Nous 700 / 9,100 = +7.7%.
        self.assertIn("| **Sentient** | 2,540 | +210 | +9.0% | — | — | 1,030 |", md)
        self.assertIn("| Nous Research | 9,800 | +700 | +7.7% | — | — | 5,800 |", md)
        self.assertLess(md.index("| **Sentient** | 2,540"), md.index("| Nous Research | 9,800"))   # ranked by growth
        self.assertIn("ranks **1st of 2** for GitHub star growth", md)
        # Ghost Lab has no numbers, so it's left out of the tables instead of shown as zeros.
        self.assertNotIn("| Ghost Lab |", md)
        self.assertIn("| [**sentient-agi/fingerprinting**](https://github.com/sentient-agi/fingerprinting) | 380 | +70 |", md)
        self.assertIn("| [LUMIA-Group/HuRef](https://github.com/LUMIA-Group/HuRef) | 900 | +700 | +350.0% |", md)

    def test_peer_baseline_skips_a_missed_day(self):
        h = self.build(10)
        h = [r for r in h if not (r[0] == day(2) and r[1] == "peer")]   # peers failed on the baseline day
        s = track.summarize(h, cfg=PEER_CFG)                            # today = day 9, baseline day 2
        nous = [o for o in s["peers"]["orgs"] if o["name"] == "Nous Research"][0]
        self.assertEqual(nous["github_stars"][1], 9000 + 100)           # falls back to day 1

    def test_our_repo_uses_older_main_rows(self):
        # Sentient was tracked for 9 days before peers were added on day 8.
        h = HistoryTests.build(HistoryTests(), 8)
        got, _ = track.peer_rows(PEER_CFG, day(8), get=peer_get(bump=80))
        h = track.merge(h, got, day(8))
        s = track.summarize(h, cfg=PEER_CFG)
        fp = s["peers"]["groups"][0]["repos"][0]
        self.assertEqual(fp["name"], "sentient-agi/fingerprinting")
        self.assertEqual(fp["stars"][:2], (380, 310))   # baseline from the main GitHub rows on day 1
        self.assertIsNone(s["peers"]["groups"][0]["repos"][1]["stars"][1])   # HuRef has no baseline yet

    def test_growth_formatting(self):
        self.assertEqual(track.fmt_growth(110, 100), "+10.0%")
        self.assertEqual(track.fmt_growth(99, 100), "-1.0%")
        self.assertEqual(track.fmt_growth(100, 100), "0.0%")
        self.assertEqual(track.fmt_growth(5, 0), "—")
        self.assertEqual(track.fmt_growth(None, 3), "—")
        self.assertEqual([track.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22)],
                         ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd"])

    def test_no_peers_no_section(self):
        s = track.summarize(HistoryTests.build(HistoryTests(), 2), cfg=CFG)
        self.assertIsNone(s["peers"])
        self.assertNotIn("Compared with peers", track.render_report(s))


LAUNCH_CFG = {"launches": [
    {"date": "2026-12-10", "name": "Blog", "repos": ["sentient-agi/fingerprinting"]},
    {"date": "2026-12-01", "name": "Foundation", "repos": "all"},
    {"date": "2027-01-01", "name": "Not yet", "repos": "all"},
]}


def week(sunday, days):
    """One week as the star history endpoint returns it."""
    ts = int(dt.datetime.fromisoformat(sunday + "T00:00:00+00:00").timestamp())
    return {"week": ts, "total": sum(days), "days": days}


# Newest week first, as GitHub sends them. Today is Sat 2026-12-12.
#   fingerprinting: 2 stars in Dec 3-9, 6 in Dec 10-12, 1 on Nov 1.
#   EvoSkill: 1 on Nov 25, 2 on Dec 1-2.
FP_WEEKS = [week("2026-12-06", [0, 0, 0, 1, 2, 2, 2]),   # Dec 6-12: 1 on Dec 9, 6 from Dec 10
            week("2026-11-29", [0, 0, 0, 0, 0, 1, 0]),   # Dec 4
            week("2026-11-22", [0, 0, 0, 0, 0, 0, 0]),
            week("2026-11-15", [0, 0, 0, 0, 0, 0, 0]),
            week("2026-11-08", [0, 0, 0, 0, 0, 0, 0]),
            week("2026-11-01", [1, 0, 0, 0, 0, 0, 0])]   # Nov 1
EVO_WEEKS = [week("2026-11-29", [0, 0, 1, 1, 0, 0, 0]),  # Dec 1, Dec 2
             week("2026-11-22", [0, 0, 0, 1, 0, 0, 0])]  # Nov 25


def history_get(url, headers=None):
    u = urllib.parse.urlparse(url)
    q = urllib.parse.parse_qs(u.query)
    weeks = {"/repos/sentient-agi/fingerprinting/stargazers/history": FP_WEEKS,
             "/repos/sentient-agi/EvoSkill/stargazers/history": EVO_WEEKS}
    if u.path == "/repos/sentient-agi/broken/stargazers/history":
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
    if u.path == "/repos/sentient-agi/locked/stargazers/history":
        e = urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        e.detail = "Resource not accessible by integration"
        raise e
    per_page, page = int(q["per_page"][0]), int(q["page"][0])
    return weeks[u.path][(page - 1) * per_page: page * per_page], ""


class LaunchTests(unittest.TestCase):
    OWN = ["sentient-agi/fingerprinting", "sentient-agi/EvoSkill"]

    def setUp(self):
        self.page_size = track.STAR_HISTORY_PAGE
        track.STAR_HISTORY_PAGE = 4   # so the fingerprinting history spans two pages

    def tearDown(self):
        track.STAR_HISTORY_PAGE = self.page_size

    def series(self, cfg=LAUNCH_CFG):
        return track.fetch_star_histories(track.star_history_repos(cfg, self.OWN), "2026-12-12", get=history_get)

    def test_star_history_by_day_across_pages(self):
        days = track.star_history("sentient-agi/fingerprinting", "2026-12-12", get=history_get)
        self.assertEqual(days[0], ("2026-11-01", 1))               # oldest first, from the second page
        self.assertEqual(days[-1], ("2026-12-12", 2))              # nothing after today
        self.assertEqual(sum(n for _, n in days), 9)
        self.assertEqual(dict(days)["2026-12-09"], 1)
        self.assertEqual(len(days), 42)                            # six whole weeks, every day present

    def test_counts_before_and_after(self):
        series, notes = self.series()
        self.assertEqual(notes, [])
        rows = track.summarize_launches(LAUNCH_CFG, series, self.OWN, "2026-12-12")
        self.assertEqual([r["name"] for r in rows], ["Not yet", "Blog", "Foundation"])   # newest first
        blog = rows[1]
        self.assertEqual((blog["before7"], blog["after7"], blog["days_after7"]), (2, 6, 3))
        self.assertEqual((blog["before30"], blog["after30"]), (2, 6))
        found = rows[2]   # "all" = both repos; Dec 1 to Dec 7 is the week after
        self.assertEqual((found["before7"], found["after7"], found["days_after7"]), (1, 3, 7))
        self.assertTrue(rows[0]["future"])

    def test_render(self):
        series, _ = self.series()
        rows = track.summarize_launches(LAUNCH_CFG, series, self.OWN, "2026-12-12")
        md = "\n".join(track.render_launches(rows))
        # 6 stars in 3 days vs 2 in 7 days: (6/3) / (2/7) = 7.0x
        self.assertIn("| 2026-12-10 | Blog | fingerprinting | 2 | 6 (3 of 7 days so far) | 7.0× |", md)
        self.assertIn("| 2026-12-01 | Foundation | All repos | 1 | 3 | 3.0× |", md)
        self.assertNotIn("Not yet", md)

    def test_rate_change(self):
        self.assertEqual(track.fmt_rate_change(0, 5, 7, 7), "new")
        self.assertEqual(track.fmt_rate_change(0, 0, 7, 7), "—")
        self.assertEqual(track.fmt_rate_change(10, 5, 7, 7), "0.5×")
        self.assertEqual(track.fmt_rate_change(3, 1, 7, 0), "—")

    def test_failures_are_noted_not_fatal(self):
        cfg = {"launches": [{"date": "2026-12-10", "name": "X",
                             "repos": ["sentient-agi/broken", "sentient-agi/locked", "sentient-agi/EvoSkill"]}]}
        series, notes = self.series(cfg)
        self.assertEqual(sorted(series), ["sentient-agi/EvoSkill"])
        self.assertIn("sentient-agi/broken: star history not found (404); check the name in config.json.", notes)
        self.assertIn('sentient-agi/locked: star history refused (403): GitHub said '
                      '"Resource not accessible by integration".', notes)
        rows = track.summarize_launches(cfg, series, self.OWN, "2026-12-12")
        md = "\n".join(track.render_launches(rows, notes))
        self.assertIn("Star history couldn't be fetched for some repos", md)

    def test_chart_repos_are_fetched_and_saved(self):
        cfg = dict(LAUNCH_CFG, star_history_repos=["sentient-agi/fingerprinting"])
        self.assertEqual(track.star_history_repos({"star_history_repos": ["a/b"]}, self.OWN), ["a/b"])
        series, _ = self.series(cfg)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "data", "star_history.csv")
            track.save_star_history(series, cfg["star_history_repos"], path)
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        self.assertEqual(lines[0], "repo,date,new_stars,total_stars")
        self.assertEqual(lines[1], "sentient-agi/fingerprinting,2026-11-01,1,1")
        self.assertEqual(lines[-1], "sentient-agi/fingerprinting,2026-12-12,2,9")   # running total
        self.assertEqual(len(lines), 1 + 42)

    def test_section_placed_before_peers(self):
        s = track.summarize(PeerTests.build(PeerTests(), 2), cfg=PEER_CFG)
        series, _ = self.series()
        md = track.render_report(s, launches=track.summarize_launches(LAUNCH_CFG, series, self.OWN, "2026-12-12"))
        self.assertLess(md.index("## Launches"), md.index("## Compared with peers"))

    def test_error_wording(self):
        e = urllib.error.HTTPError("u", 403, "Forbidden", {}, None)
        e.detail = "API rate limit exceeded for installation"
        self.assertEqual(track.describe_error(e), "refused (403) by GitHub's rate limit; it should work on the next run")


class ChartTests(unittest.TestCase):
    TODAY = "2026-12-12"

    def series(self):
        def days(start, counts):
            d0 = dt.date.fromisoformat(start)
            return [((d0 + dt.timedelta(days=i)).isoformat(), n) for i, n in enumerate(counts)]
        return {
            "us/ours": days("2025-01-01", [0] * 30 + [50] * 40 + [1] * 640),     # about 2,700 stars
            "them/big": days("2024-06-01", [1] * 924),                            # 924 stars
            "them/small": days("2025-03-01", [0, 1, 0, 2] * 160),                 # 480 stars
        }

    CHART = {"title": "Test", "file": "test.svg", "ours": ["us/ours"], "repos": ["us/ours", "them/big", "them/small", "them/none"]}

    def test_svg_parts(self):
        svg = track.render_star_chart(self.CHART, self.series(), self.TODAY)
        self.assertTrue(svg.startswith('<svg xmlns="http://www.w3.org/2000/svg"'))
        self.assertIn('stroke="#D62828"', svg)                    # ours in red
        self.assertIn('stroke="#000000"', svg)                    # the biggest other in black
        self.assertIn('stroke="#949494"', svg)                    # the smallest in light grey
        for label in ("1", "10", "100", "1k", "10k"):
            self.assertIn(f'font-size="20">{label}</text>', svg)
        self.assertIn(">us/ours</text>", svg)
        self.assertNotIn("them/none", svg)                       # no history, left out
        self.assertIn('filter="url(#xkcdify)"', svg)
        self.assertIn("GitHub Stars (log scale)", svg)
        self.assertNotIn("@font-face", svg)                       # no font fetched: falls back to Comic Sans

    def test_font_is_embedded(self):
        svg = track.render_star_chart(self.CHART, self.series(), self.TODAY, font=("font/woff2", "QUJD"))
        self.assertIn("src:url(data:font/woff2;base64,QUJD)", svg)

    def test_no_history_no_chart(self):
        self.assertIsNone(track.render_star_chart({"repos": ["x/y"]}, {}, self.TODAY))
        self.assertIsNone(track.render_star_chart({"repos": ["x/y"]}, {"x/y": [("2026-01-01", 0)]}, self.TODAY))

    def test_legend_avoids_lines(self):
        # A repo near the top all the way across fills the top left, so the legend moves.
        series = self.series()
        series["them/huge"] = [((dt.date(2024, 5, 1) + dt.timedelta(days=i)).isoformat(), 20000 if i == 0 else 0)
                               for i in range(956)]
        chart = dict(self.CHART, repos=self.CHART["repos"] + ["them/huge"])
        svg = track.render_star_chart(chart, series, self.TODAY)
        self.assertNotIn('<rect x="102" y="22"', svg)             # not the top-left spot
        self.assertIn('rx="10" fill="#fff" stroke="#000"', svg)    # but a legend is still drawn

    def test_write_charts_and_report(self):
        cfg = {"charts": [self.CHART, dict(self.CHART, title="Empty", file="empty.svg", repos=["x/y"])]}
        seen = []
        with tempfile.TemporaryDirectory() as d:
            made = track.write_charts(cfg, self.series(), self.TODAY, out_dir=d,
                                      font_fetch=lambda text: seen.append(text) or None)
            self.assertEqual(made, [("Compared with peers", "Test", "test.svg")])   # the empty chart is skipped
            self.assertTrue(os.path.exists(os.path.join(d, "test.svg")))
            self.assertFalse(os.path.exists(os.path.join(d, "empty.svg")))
        self.assertEqual(len(seen), 1)                               # one font fetch for all charts
        self.assertIn("them/small", seen[0])
        s = track.summarize(HistoryTests.build(HistoryTests(), 2), cfg=CFG)
        md = track.render_report(s, charts=made, launches=[])
        self.assertIn("## Charts", md)
        self.assertIn("### Compared with peers", md)
        self.assertIn("![Test](data/charts/test.svg)", md)
        self.assertLess(md.index("## Charts"), md.index("## GitHub repos"))   # right after the totals

    def test_chart_font(self):
        css = b"@font-face { src: url(https://fonts.gstatic.com/l/font?kit=abc) format('woff2'); }"
        calls = []
        def get_bytes(url):
            calls.append(url)
            return css if "googleapis" in url else b"FONT"
        self.assertEqual(track.chart_font("ab a", get_bytes), ("font/woff2", "Rk9OVA=="))
        self.assertIn("text=%20ab", calls[0])                        # each character once
        self.assertIsNone(track.chart_font("x", lambda url: (_ for _ in ()).throw(OSError("offline"))))
        self.assertIsNone(track.chart_font("x", lambda url: b"no font here"))

    def test_star_history_repos_include_charts(self):
        self.assertEqual(track.star_history_repos({"charts": [{"repos": ["a/b", "c/d"]}]}, []), ["a/b", "c/d"])


class MoreChartTests(unittest.TestCase):
    OWN = ["sentient-agi/fingerprinting", "sentient-agi/EvoSkill"]
    CFG = dict(PEER_CFG, name="Sentient", launches=[
        {"date": "2026-12-04", "name": "Fingerprinting release", "short": "Release", "repos": ["sentient-agi/fingerprinting"]},
        {"date": "2026-12-09", "name": "Blog post", "short": "Blog", "repos": "all"},
        {"date": "2026-11-01", "name": "Old news", "repos": "all"}])

    def series(self):
        return track.fetch_star_histories(self.OWN, "2026-12-12", get=history_get)[0]

    def setUp(self):
        self.page_size, track.STAR_HISTORY_PAGE = track.STAR_HISTORY_PAGE, 4

    def tearDown(self):
        track.STAR_HISTORY_PAGE = self.page_size

    def test_stars_total_adds_up_and_marks_launches(self):
        parts = track.chart_parts({"kind": "stars_total"}, self.CFG, self.series(), [], self.OWN, "2026-12-12")
        svg = track.svg_document(parts)
        self.assertIn('font-weight="700">12</text>', svg)           # 9 + 3 stars, labelled at the line end
        self.assertIn(">Release + Blog</text>", svg)                 # launches 5 days apart share one marker
        self.assertIn(">Old news</text>", svg)                       # no short name: the full name
        self.assertIn('stroke-dasharray="5 6"', svg)
        self.assertNotIn("(log scale)", svg)                         # one line: an ordinary scale
        self.assertNotIn('rx="10" fill="#fff"', svg)                 # no legend for one line

    def test_stars_by_repo_takes_the_biggest(self):
        parts = track.chart_parts({"kind": "stars_by_repo", "top": 1}, self.CFG, self.series(), [], self.OWN, "2026-12-12")
        svg = track.svg_document(parts)
        self.assertIn("sentient-agi/fingerprinting", svg)
        self.assertNotIn("sentient-agi/EvoSkill", svg)

    def test_metric_chart_needs_two_days(self):
        chart = {"kind": "metric", "metric": "github_forks"}
        self.assertIsNone(track.chart_parts(chart, self.CFG, {}, PeerTests.build(PeerTests(), 1), [], "2026-12-12"))
        parts = track.chart_parts(chart, self.CFG, {}, PeerTests.build(PeerTests(), 3), [], "2026-12-12")
        svg = track.svg_document(parts)
        self.assertIn(">Forks</text>", svg)
        self.assertIn('font-weight="700">170</text>', svg)           # all forks, same each day
        self.assertIn(">Dec 1</text>", svg)                           # a short history gets day labels

    def test_peer_growth_chart(self):
        history = PeerTests.build(PeerTests(), 9)                     # Sentient +30 stars a day, Nous +100
        parts = track.chart_parts({"kind": "peers", "metric": "github_stars"}, self.CFG, {}, history, [], "2026-12-12")
        svg = track.svg_document(parts)
        self.assertIn(">Growth since Dec 1 (%)</text>", svg)
        self.assertIn('font-weight="700">+10.4%</text>', svg)        # 2,540 / 2,300
        self.assertIn(">+8.9%</text>", svg)                           # Nous: 9,800 / 9,000
        self.assertIn(">Nous Research</text>", svg)
        self.assertNotIn("Ghost Lab", svg)                            # no numbers, no line
        self.assertIn(f'stroke="{track.CHART_RED}"', svg)

    def test_repo_growth_chart(self):
        history = PeerTests.build(PeerTests(), 9)                     # ours +10 stars a day, HuRef +100
        chart = {"kind": "repo_growth", "group": "Fingerprinting"}
        parts = track.chart_parts(chart, self.CFG, {}, history, [], "2026-12-12")
        svg = track.svg_document(parts)
        self.assertIn(">Star growth since Dec 1 (%)</text>", svg)
        self.assertIn('font-weight="700">+26.7%</text>', svg)        # ours: 380 / 300
        self.assertIn(">+800.0%</text>", svg)                         # HuRef: 900 / 100
        self.assertIn(">LUMIA-Group/HuRef</text>", svg)
        self.assertNotIn("missing/repo", svg)                         # no numbers, no line
        self.assertIn(f'stroke="{track.CHART_RED}"', svg)
        # Repos can also be listed by hand, and one day isn't enough to draw.
        listed = {"kind": "repo_growth", "repos": ["LUMIA-Group/HuRef", "sentient-agi/fingerprinting"]}
        self.assertIsNotNone(track.chart_parts(listed, self.CFG, {}, history, [], "2026-12-12"))
        self.assertIsNone(track.chart_parts(chart, self.CFG, {}, PeerTests.build(PeerTests(), 1), [], "2026-12-12"))
        self.assertEqual(track.chart_section(chart), "Compared with peers")
        self.assertEqual(track.star_history_repos({"charts": [listed]}, []), [])   # no star history needed

    def test_peer_chart_needs_two_orgs(self):
        self.assertIsNone(track.chart_parts({"kind": "peers", "metric": "github_stars"}, CFG, {},
                                            HistoryTests.build(HistoryTests(), 3), [], "2026-12-12"))

    def test_sections_and_own_repos(self):
        self.assertEqual(track.chart_section({"kind": "metric"}), "Tracked daily")
        self.assertEqual(track.chart_section({"kind": "stars_total"}), "Sentient on GitHub")
        self.assertEqual(track.chart_section({"title": "x"}), "Compared with peers")
        self.assertEqual(track.chart_section({"kind": "metric", "section": "Mine"}), "Mine")
        self.assertEqual(track.star_history_repos({"charts": [{"kind": "stars_total"}]}, ["a/b"]), ["a/b"])
        self.assertEqual(track.star_history_repos({"charts": [{"kind": "metric"}]}, ["a/b"]), [])
        md = "\n".join(track.render_charts([("Tracked daily", "Forks", "f.svg")], "2026-12-11"))
        self.assertIn("which started on 2026-12-11", md)

    def test_number_helpers(self):
        self.assertEqual(track.fmt_short(950), "950")
        self.assertEqual(track.fmt_short(14209), "14.2k")
        self.assertEqual(track.fmt_short(2000), "2k")
        self.assertEqual(track.fmt_short(68475030), "68.5M")
        ticks = track.nice_ticks(0, 14209)
        self.assertEqual(ticks[0], 0)
        self.assertGreaterEqual(ticks[-1], 14209)
        self.assertLessEqual(len(ticks), 8)
        self.assertEqual(track.grey_shades(3), ["#000000", "#4A4A4A", "#949494"])
        self.assertTrue(all(t == int(t) for t in track.nice_ticks(150, 152, whole=True)))   # no 150.5 likes
        self.assertIn(0.05, track.nice_ticks(0, 0.2))                                       # percentages can


class EmailTests(unittest.TestCase):
    def setUp(self):
        self.env = {k: os.environ.pop(k, None) for k in ("RESEND_API_KEY", "REPORT_EMAIL_TO", "REPORT_EMAIL_FROM")}

    def tearDown(self):
        for k, v in self.env.items():
            if v is not None:
                os.environ[k] = v
            else:
                os.environ.pop(k, None)

    def summary(self):
        return track.summarize(HistoryTests.build(HistoryTests(), 9))

    def test_skipped_without_settings(self):
        self.assertFalse(track.send_email(self.summary(), get_post=lambda req: self.fail("should not send")))

    def test_sends_with_settings(self):
        os.environ.update(RESEND_API_KEY="re_test", REPORT_EMAIL_TO="a@x.com, b@x.com",
                          REPORT_EMAIL_FROM="Tracker <tracker@sentient.foundation>")
        sent = {}

        def post(req):
            import json
            sent["url"] = req.full_url
            sent["auth"] = req.get_header("Authorization")
            sent["body"] = json.loads(req.data)
            return True

        self.assertTrue(track.send_email(self.summary(), get_post=post))
        self.assertEqual(sent["url"], "https://api.resend.com/emails")
        self.assertEqual(sent["auth"], "Bearer re_test")
        self.assertEqual(sent["body"]["to"], ["a@x.com", "b@x.com"])
        self.assertIn("GitHub stars, all repos", sent["body"]["html"])
        self.assertIn("sentient-agi/EvoSkill", sent["body"]["html"])
        self.assertNotIn("compared with peers", sent["body"]["html"])

    def test_email_includes_peers(self):
        s = track.summarize(PeerTests.build(PeerTests(), 9), cfg=PEER_CFG)
        body = track.render_email(s)
        self.assertIn("Growth this week compared with peers", body)
        self.assertIn("<td style=\"padding:4px 10px\">Nous Research</td><td style=\"padding:4px 10px\">+7.7%</td>", body)


if __name__ == "__main__":
    unittest.main()
