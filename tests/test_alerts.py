"""Tests for alerts.py on sample data (no network)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import alerts  # noqa: E402

KEY = ("repo", "a/b", "stars")


def series(gains, start=1, skip=()):
    values, total = {"2026-12-01": 1000}, 1000
    for n, g in enumerate(gains, 2):
        total += g
        if n not in skip:
            values[f"2026-12-{n:02d}"] = total
    return {KEY: values}


def jumps(gains, **kw):
    return alerts.find_jumps(series(gains, **kw), f"2026-12-{len(gains) + 1:02d}", alerts.DEFAULTS)


class Jumps(unittest.TestCase):
    def test_big_day_is_a_jump(self):
        (a,) = jumps([20, 30, 25, 25, 20, 200])
        self.assertEqual((a["gain"], a["typical"], a["total"]), (200, 25, 1320))

    def test_normal_small_or_early_days_are_not(self):
        self.assertEqual(jumps([20, 30, 25, 25, 20, 60]), [])   # under 3 times the usual
        self.assertEqual(jumps([0, 0, 0, 0, 0, 24]), [])        # under the minimum gain
        self.assertEqual(jumps([20, 30, 25, 200]), [])          # not enough earlier days

    def test_missed_days_are_spread_out(self):
        self.assertEqual(jumps([30] * 9, skip=(7, 8, 9)), [])

    def test_only_todays_numbers_count(self):
        self.assertEqual(alerts.find_jumps(series([20] * 6 + [500]), "2026-12-20", alerts.DEFAULTS), [])


class Sources(unittest.TestCase):
    CFG = {"peers": [{"name": "Peer", "github_orgs": ["peer"], "huggingface_authors": ["Peer"]}],
           "peer_repo_groups": [{"title": "t", "ours": ["us/x"], "theirs": ["peer/r"]}]}

    def test_fetch_new_and_repeat(self):
        def get(url, headers=None):
            if "github" in url:
                return [{"full_name": "peer/r", "stargazers_count": 9, "created_at": "2026-12-22T01:00:00Z"},
                        {"full_name": "peer/f", "fork": True, "created_at": "2026-12-22T01:00:00Z"}], ""
            if "/models" in url:
                return [{"id": "Peer/old", "likes": 5, "downloadsAllTime": 7, "createdAt": "2025-01-01T00:00:00.000Z"}], ""
            raise OSError("down")
        items, notes = alerts.fetch_items(self.CFG, get)
        self.assertEqual([i["name"] for i in items], ["peer/r", "Peer/old"])
        self.assertEqual(len(notes), 1)
        new = alerts.find_new(items, [], "2026-12-23", alerts.DEFAULTS)
        self.assertEqual([a["name"] for a in new], ["peer/r"])
        self.assertEqual(alerts.find_new(items, new, "2026-12-24", alerts.DEFAULTS), [])
        self.assertEqual(len(alerts.find_new(items, new, "2026-12-23", alerts.DEFAULTS)), 1)

    def test_our_repos_are_left_out(self):
        rows = [{"date": "2026-12-01", "source": "peer", "kind": "repo", "name": n, "metric": "stars", "value": "1"}
                for n in ("us/x", "peer/r")]
        self.assertEqual(list(alerts.build_series(self.CFG, rows, [])), [("repo", "peer/r", "stars")])

    def test_clues(self):
        def get(url, headers=None):
            if "releases" in url:
                return [{"tag_name": "v2", "published_at": "2026-12-20T00:00:00Z", "html_url": "https://x"}], ""
            return {"hits": [{"url": "https://github.com/peer/r", "points": 80, "objectID": "1"},
                             {"url": "https://other.com", "points": 900, "objectID": "2"}]}, ""
        text = alerts.find_clues({"kind": "repo", "name": "peer/r"}, "2026-12-21", get)
        self.assertIn("Released v2", text)
        self.assertIn("80 points", text)
        self.assertNotIn("900", text)


if __name__ == "__main__":
    unittest.main()
