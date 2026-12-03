"""Learning loop: review -> own rule -> rule checked in next games, patterns with proof, spaced repetition."""
import tempfile
import unittest

from jc import lernen


def death(zone="jungle_enemy", enemies=1, wp=-4.0, cost=None, t=500, lvl=0):
    return {"t": t, "zone": zone, "zone_de": "im Gegner-Jungle", "zone_en": "in the enemy jungle", "enemies": enemies,
            "wp": wp, "cost": cost or [], "lvl_diff": lvl, "severity": 2, "lesson": "x", "lesson_en": "x"}


def game(i, deaths, clips=None):
    return {"match_id": f"M{i}", "game_start": 1000 + i * 100, "champion": "Vi", "win": i % 2 == 0, "deaths": deaths,
            "session_id": "S" if clips else None, "clips": clips or []}


class LernenTest(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(lernen.classify(death(cost=["Drache"])), "pre_obj")
        self.assertEqual(lernen.classify(death(enemies=3)), "outnum")
        self.assertEqual(lernen.classify(death()), "enemy_jg")
        self.assertEqual(lernen.classify(death(zone="river", lvl=-2)), "lvl_gap")
        self.assertEqual(lernen.classify(death(zone="mid")), "lane")

    def test_patterns_show_proof(self):
        old = [game(i, [death(), death(t=900)]) for i in range(6)]
        new = [game(10 + i, [death(zone="mid")]) for i in range(6)]
        p = lernen.patterns(list(reversed(old + new)))
        ej = next(x for x in p["types"] if x["type"] == "enemy_jg")
        self.assertEqual(ej["before"], 2.0)
        self.assertEqual(ej["recent"], 0.0)
        self.assertEqual(ej["trend"], "down")
        self.assertEqual(p["top"]["type"], "enemy_jg")

    def test_review_rule_and_check(self):
        with tempfile.TemporaryDirectory() as d:
            g1 = game(1, [death(wp=-2), death(enemies=3, wp=-9, t=800)], clips=[{"type": "death", "t": 805, "file": "01.mp4"}])
            data = lernen.load("a#1", d)
            item = lernen.pending_review(data, [g1], now=1200)
            self.assertEqual(item["type"], "outnum")
            self.assertEqual(item["clip"], {"session_id": "S", "file": "01.mp4"})
            rule = lernen.submit_review(data, item, 0, now=1150)
            self.assertIn("zähle", rule["text"])
            self.assertEqual(len(data["cards"]), 1)
            self.assertIsNone(lernen.pending_review(data, [g1], now=1200))
            later = [game(3, [death(zone="mid")]), game(4, [death(enemies=4)]), game(5, [])]
            r = lernen.check_rules(data, later + [g1])
            self.assertEqual([c["ok"] for c in r["checks"]], [True, False, True])
            self.assertEqual(r["streak"], 1)
            lernen.save("a#1", data, d)

    def test_spaced_repetition(self):
        data = {"rules": [], "reviews": {}, "cards": []}
        item = {"match_id": "M1", "t": 100, "type": "river", "clip": {"session_id": "S", "file": "f"}}
        lernen.submit_review(data, item, 3, now=0)          # "war okay" -> no rule, but a card
        self.assertEqual(data["rules"], [])
        self.assertIsNone(lernen.due_card(data, now=86400))
        c = lernen.due_card(data, now=3 * 86400 + 1)
        self.assertIn("river", [o["type"] for o in c["options"]])
        self.assertEqual(len(c["options"]), 3)
        self.assertEqual(lernen.answer_card(data, c["id"], "lane", now=4 * 86400)["next_days"], 1)
        r = lernen.answer_card(data, c["id"], "river", now=5 * 86400)
        self.assertTrue(r["ok"])
        self.assertEqual(r["next_days"], 7)


if __name__ == "__main__":
    unittest.main()
