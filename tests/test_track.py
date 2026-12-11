"""Tests for track.py on sample API responses (no network).

Run from the repo root: python3 -m unittest discover tests
"""
import datetime as dt
import os
import sys
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
