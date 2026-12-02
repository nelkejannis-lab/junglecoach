import unittest

from jc import deaths


def tl(events, levels):
    return {"info": {"frames": [{"timestamp": 0, "events": [], "participantFrames": {}},
                                {"timestamp": 360000, "events": events,
                                 "participantFrames": {str(k): {"level": v} for k, v in levels.items()}}]}}


MATCH = {"info": {"participants": [
    {"puuid": "me", "participantId": 1, "teamId": 100, "teamPosition": "JUNGLE", "championName": "Vi"},
    {"puuid": "x", "participantId": 6, "teamId": 200, "teamPosition": "JUNGLE", "championName": "Viego"},
    {"puuid": "y", "participantId": 7, "teamId": 200, "teamPosition": "MIDDLE", "championName": "Ahri"}]}}


class DeathsTest(unittest.TestCase):
    def test_enemy_jungle_death_that_cost_dragon(self):
        ev = [{"type": "CHAMPION_KILL", "timestamp": 400000, "victimId": 1, "killerId": 6, "assistingParticipantIds": [7],
               "position": {"x": 10500, "y": 6000},
               "victimDamageReceived": [{"participantId": 6}, {"participantId": 7}]},
              {"type": "ELITE_MONSTER_KILL", "timestamp": 450000, "killerTeamId": 200, "monsterType": "DRAGON"}]
        d = deaths.death_context(MATCH, tl(ev, {1: 5, 6: 7}), "me")
        self.assertEqual(len(d), 1)
        self.assertEqual(d[0]["zone"], "jungle_enemy")
        self.assertEqual(d[0]["enemies"], 2)
        self.assertEqual(d[0]["lvl_diff"], -2)
        self.assertEqual(d[0]["cost"], ["Drache"])
        self.assertEqual(d[0]["severity"], 3)
        self.assertIn("Gegner-Jungle", d[0]["lesson"])

    def test_zones(self):
        self.assertEqual(deaths.zone(1000, 1000, 100), "base_own")
        self.assertEqual(deaths.zone(7400, 7400, 100), "mid")
        self.assertEqual(deaths.zone(1000, 9000, 100), "top")
        self.assertEqual(deaths.zone(5000, 9800, 200), "river")


if __name__ == "__main__":
    unittest.main()


class WinProbTest(unittest.TestCase):
    def test_lost_dragon_after_death_costs_win_probability(self):
        ev = [{"type": "CHAMPION_KILL", "timestamp": 400000, "victimId": 1, "killerId": 6, "position": {"x": 10500, "y": 6000}},
              {"type": "ELITE_MONSTER_KILL", "timestamp": 450000, "killerTeamId": 200, "monsterType": "DRAGON"}]
        d = deaths.death_context(MATCH, tl(ev, {1: 5, 6: 7}), "me")[0]
        self.assertLess(d["wp"], -2)
        self.assertEqual(d["severity"], 3)

    def test_fit_learns_gold_matters(self):
        import random
        from jc import winprob
        random.seed(1)
        S = []
        for _ in range(1500):
            x = {k: 0.0 for k in winprob.FEATS}
            x["gd"] = random.uniform(-4, 4)
            S.append((x, 1 if random.random() < 1 / (1 + 2.718 ** (-0.8 * x["gd"])) else 0))
        m = winprob.fit(S, iters=200)
        self.assertGreater(m["gd"], 0.4)
