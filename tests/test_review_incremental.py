"""The analysis only downloads games it has not analysed before."""
import unittest
from unittest import mock

from jc import review


class IncrementalReviewTest(unittest.TestCase):
    def test_only_new_games_are_loaded(self):
        calls = []

        class API:
            def __init__(self, *a):
                pass

            def get(self, path, params=None):
                calls.append(path)
                if "accounts" in path:
                    return {"puuid": "me"}
                if path.endswith("/ids"):
                    return ["M3", "M2", "M1"]
                mid = path.split("/")[-1]
                return {"metadata": {"matchId": mid}, "info": {"gameDuration": 1800, "gameStartTimestamp": 1, "participants": [
                    {"puuid": "me", "teamPosition": "TOP", "teamId": 100, "championName": "Gwen", "win": True,
                     "kills": 1, "deaths": 1, "assists": 1}]}}
        prev = {"games": [], "other_games": [{"match_id": m, "champion": "Gwen", "role": "TOP", "stats": {}, "learnings": None, "deaths": [], "board": None, "highlights": []} for m in ("M1", "M2")]}
        with mock.patch.object(review, "RiotAPI", API):
            r = review.run("k", "euw1", "a#b", prev=prev)
        # only the one new game is downloaded (match + timeline for its learnings) – the known ones are reused
        self.assertEqual([c for c in calls if "/matches/" in c and not c.endswith("ids")],
                         ["/lol/match/v5/matches/M3", "/lol/match/v5/matches/M3/timeline"])
        self.assertEqual([g["match_id"] for g in r["other_games"]], ["M3", "M2", "M1"])

    def test_flex_and_normal_games_show_up_aram_is_skipped(self):
        queues = {"EUW1_6": 450, "EUW1_5": 440, "EUW1_4": 400, "EUW1_3": 420}

        class API:
            def __init__(self, *a):
                pass

            def get(self, path, params=None):
                if "accounts" in path:
                    return {"puuid": "me"}
                if path.endswith("/ids"):
                    return ["EUW1_5", "EUW1_3"] if params.get("type") == "ranked" else ["EUW1_6", "EUW1_4"]
                if path.endswith("/timeline"):
                    raise RuntimeError("no timeline")
                mid = path.split("/")[-1]
                return {"metadata": {"matchId": mid}, "info": {"gameDuration": 1800, "queueId": queues[mid],
                        "gameStartTimestamp": int(mid[-1]) * 1000, "participants": [
                    {"puuid": "me", "teamPosition": "MIDDLE", "teamId": 100, "championName": "Ahri", "win": True,
                     "kills": 1, "deaths": 1, "assists": 1}]}}
        with mock.patch.object(review, "RiotAPI", API):
            r = review.run("k", "euw1", "a#b")
        self.assertEqual([g["match_id"] for g in r["other_games"]], ["EUW1_5", "EUW1_4", "EUW1_3"])
        self.assertEqual(r["skipped"], ["EUW1_6"])
        self.assertEqual(r["other_games"][0]["queue"], 440)


    def test_normals_shown_but_not_rated(self):
        from jc.gamescore import is_ranked
        self.assertTrue(is_ranked({"queue": 420}) and is_ranked({"queue": 440}) and is_ranked({}))
        self.assertFalse(is_ranked({"queue": 400}) or is_ranked({"queue": 480}))
        import tempfile, os
        from jc import app
        with tempfile.TemporaryDirectory() as d, mock.patch.object(app, "HISTORY_DIR", d):
            h = app.save_history("x#1", {"games": [], "other_games": [
                {"match_id": "A", "stats": {"kp": 1}, "queue": 420}, {"match_id": "B", "stats": {"kp": 1}, "queue": 480}]})
        self.assertIn("A", h)
        self.assertNotIn("B", h)


if __name__ == "__main__":
    unittest.main()
