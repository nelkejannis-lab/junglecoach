"""Tracked tasks: 3 tasks from the coach focus, checked off automatically after 3 hits in 5 ranked games."""
import tempfile
import unittest

from jc import quests
from jc.coach import _fmt

FOCUS = [{"metric": "cs10", "label": "CS @10", "title": "Farm", "higher": True, "target_val": 60, "levels": [55, 60, 70], "med": 50, "role": "MIDDLE"},
         {"metric": "deaths", "label": "Tode", "title": "Überleben", "higher": False, "target_val": 5, "levels": [6, 5, 3], "med": 7, "role": "MIDDLE"},
         {"metric": "vpm", "label": "Sicht/Min", "title": "Sicht", "higher": True, "target_val": 0.8, "levels": [0.7, 0.8, 1.0], "med": 0.75, "role": "MIDDLE"}]
PLAN = {"focus": FOCUS, "main_role": "MIDDLE"}


def g(i, cs, deaths=8, vpm=0.5):
    return {"match_id": f"M{i}", "game_start": 1000 + i * 100, "role": "MIDDLE", "champion": "Ahri", "win": True,
            "stats": {"cs10": cs, "deaths": deaths, "vpm": vpm}}


class QuestTest(unittest.TestCase):
    def test_three_tasks_start_at_your_level(self):
        with tempfile.TemporaryDirectory() as d:
            v = quests.update("a#1", PLAN, [], _fmt, directory=d, now=900)
        self.assertEqual([q["metric"] for q in v["active"]], ["cs10", "deaths", "vpm"])
        self.assertEqual(v["active"][0]["level"], 1)   # median 50 < 55
        self.assertEqual(v["active"][2]["level"], 2)   # median 0.75 already beats level 1 (0.7)

    def test_auto_check_and_level_up(self):
        with tempfile.TemporaryDirectory() as d:
            quests.update("a#1", PLAN, [], _fmt, directory=d, now=900)
            games = [g(1, 58), g(2, 40), g(3, 56), g(4, 60)]
            v = quests.update("a#1", PLAN, games, _fmt, directory=d, now=2000)
            self.assertEqual([q["metric"] for q in v["just_done"]], ["cs10"])
            self.assertEqual(v["xp"], 100)
            cs = next(q for q in v["active"] if q["metric"] == "cs10")
            self.assertEqual(cs["level"], 2)          # same skill, higher bar
            self.assertEqual(cs["hits"], 0)
            dq = next(q for q in v["active"] if q["metric"] == "deaths")
            self.assertEqual(dq["hits"], 0)
            self.assertEqual(len(dq["results"]), 4)
            # the same games are never counted twice
            v2 = quests.update("a#1", PLAN, games, _fmt, directory=d, now=2100)
            self.assertEqual(len(next(q for q in v2["active"] if q["metric"] == "deaths")["results"]), 4)
            self.assertEqual(v2["just_done"], [])


    def test_tab_window_live_values(self):
        with tempfile.TemporaryDirectory() as d:
            quests.update("a#1", PLAN, [], _fmt, directory=d, now=900)
            cur = quests.current("a#1", directory=d)
        cs, de = cur[0], cur[1]
        store = {}
        self.assertEqual(quests.live_value(de, {"_t": 900, "my_kda": "2/7/3"}, store), ("7", False))
        txt, ok = quests.live_value(cs, {"_t": 300, "my_cs": 30}, store)   # 30 CS at 5 min -> ~60 at 10
        self.assertEqual(txt, "60")
        self.assertTrue(ok)
        quests.live_value(cs, {"_t": 600, "my_cs": 52}, store)
        self.assertEqual(quests.live_value(cs, {"_t": 900, "my_cs": 90}, store)[0], "52")   # frozen at 10:00
        self.assertEqual(quests.live_value(cur[2], {"_t": 900}, store), (None, None))      # not in live data
        from jc import overlay
        from PIL import Image
        im, _ = overlay.render_picker([], None, lambda i: Image.new("RGBA", (64, 64)), 1.0, "de", None, "",
                                      [dict(q, results=[True], live="7", live_ok=False) for q in cur])
        self.assertGreater(im.size[1], 100)


if __name__ == "__main__":
    unittest.main()
