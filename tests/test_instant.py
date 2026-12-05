"""Instant post-game report from the recorded Live Client API + end-of-game block (no Riot Match-v5)."""
import tempfile
import unittest

from jc import instant
from tests.test_all import GD

ORDER = [("Gercool", "LeeSin", "JUNGLE"), ("A2", "Malphite", "TOP"), ("A3", "Vladimir", "MIDDLE"), ("A4", "Jinx", "BOTTOM"), ("A5", "Leona", "UTILITY")]
CHAOS = [("B1", "Viego", "JUNGLE"), ("B2", "XinZhao", "TOP"), ("B3", "Lillia", "MIDDLE"), ("B4", "MasterYi", "BOTTOM"), ("B5", "Soraka", "UTILITY")]


def player(name, champ, pos, team, t):
    m = t / 60
    smite = {"summonerSpellOne": {"displayName": "Smite" if pos == "JUNGLE" else "Flash"}, "summonerSpellTwo": {"displayName": "Flash"}}
    return {"riotIdGameName": name, "summonerName": name, "championName": champ, "rawChampionName": f"game_character_displayname_{champ}",
            "team": team, "position": pos, "level": min(18, 1 + int(m / 1.5)), "summonerSpells": smite,
            "scores": {"kills": 0, "deaths": 0, "assists": 0, "creepScore": int(m * (5 if team == "ORDER" else 6)), "wardScore": m * .8},
            "items": [{"itemID": 1036, "count": max(1, int(m // 3))}]}


def events(t):
    ev = [{"EventID": 0, "EventName": "GameStart", "EventTime": 0.0},
          {"EventID": 1, "EventName": "ChampionKill", "EventTime": 190.0, "KillerName": "Gercool", "VictimName": "B2", "Assisters": ["A2"]},
          {"EventID": 2, "EventName": "ChampionKill", "EventTime": 600.0, "KillerName": "B1", "VictimName": "Gercool", "Assisters": ["B3", "B2"]},
          {"EventID": 3, "EventName": "DragonKill", "EventTime": 640.0, "KillerName": "B1", "DragonType": "Fire", "Stolen": "False"},
          {"EventID": 4, "EventName": "TurretKilled", "EventTime": 700.0, "KillerName": "B3", "TurretKilled": "Turret_T1_C_05_A", "Assisters": []},
          {"EventID": 5, "EventName": "HeraldKill", "EventTime": 820.0, "KillerName": "Gercool", "Stolen": "False"},
          {"EventID": 6, "EventName": "GameEnd", "EventTime": 1500.0, "Result": "Lose"}]
    return [e for e in ev if e["EventTime"] <= t]


def live(t):
    ps = [player(n, c, p, "ORDER", t) for n, c, p in ORDER] + [player(n, c, p, "CHAOS", t) for n, c, p in CHAOS]
    return {"gameData": {"gameTime": t, "gameMode": "CLASSIC"}, "activePlayer": {"riotIdGameName": "Gercool"},
            "allPlayers": ps, "events": {"Events": events(t)}}


def tape(until=1500):
    tp = instant.Tape()
    t = 0
    while t <= until:
        tp.feed(GD, live(t))
        t += 20
    return tp


class InstantTests(unittest.TestCase):
    def test_report_without_riot(self):
        tp = tape()
        self.assertTrue(tp.usable)
        rep = instant.build(tp, GD, None, "EUW1_1", 420, key="1", account="Gercool#EUW")
        self.assertEqual(rep["champion"], "LeeSin")
        self.assertIs(rep["win"], False)                     # from the GameEnd event
        self.assertEqual(len(rep["deaths"]), 1)
        d = rep["deaths"][0]
        self.assertEqual(d["zone"], "unknown")                # no positions before Riot's data
        self.assertEqual(d["enemies"], 3)
        self.assertIn("Drache", d["cost"])                    # dragon right after the death
        self.assertTrue(rep["highlights"])
        self.assertTrue(len(rep["wp_series"]) >= 25)
        self.assertEqual(len(rep["board"]["players"]), 10)
        me = next(p for p in rep["board"]["players"] if p["me"])
        self.assertIsNotNone(me["score"])
        self.assertIsNone(me["puuid"])                       # placeholder ids never go to the rank lookup
        mine = next(t for t in rep["board"]["teams"] if t["mine"])
        self.assertEqual(mine["obj"]["riftHerald"], 1)

    def test_end_of_game_block_wins(self):
        eog = {"gameLength": 1510, "teams": [
            {"teamId": 100, "isWinningTeam": True, "players": [{"championId": 64, "puuid": "P-ME",
                                                                 "stats": {"CHAMPIONS_KILLED": 7, "NUM_DEATHS": 2, "ASSISTS": 9, "MINIONS_KILLED": 20,
                                                                           "NEUTRAL_MINIONS_KILLED": 150, "GOLD_EARNED": 12000,
                                                                           "TOTAL_DAMAGE_DEALT_TO_CHAMPIONS": 18000, "VISION_SCORE": 30}}]},
            {"teamId": 200, "isWinningTeam": False, "players": []}]}
        rep = instant.build(tape(), GD, eog, "EUW1_2", 420, key="2")
        self.assertIs(rep["win"], True)
        self.assertEqual(rep["kda"], "7/2/9")
        self.assertEqual(rep["cs"], 170)
        self.assertEqual(rep["duration"], 1510)
        self.assertEqual(rep["source"], "client+eog")
        me = next(p for p in rep["board"]["players"] if p["me"])
        self.assertEqual(me["puuid"], "P-ME")                # real puuid -> rank chip works

    def test_new_game_resets_tape(self):
        tp = tape(600)
        tp.feed(GD, live(10))
        self.assertEqual(len(tp.frames), 1)
        self.assertFalse(tp.usable)

    def test_save_merge(self):
        d = tempfile.mkdtemp()
        old = instant.REPORT_DIR
        instant.REPORT_DIR = d
        try:
            rep = instant.build(tape(), GD, None, "EUW1_3", 420, key="3")
            instant.save(rep)
            self.assertEqual(instant.by_match("EUW1_3")["key"], "3")
            riot = {"match_id": "EUW1_3", "deaths": [{"t": 600, "zone": "river", "zone_de": "im Fluss", "zone_en": "in the river", "enemies": 3,
                                                       "cost": [], "cost_en": [], "severity": 2, "lesson": "x", "lesson_en": "x"}],
                    "win": False, "learnings": {"good": [], "bad": [], "lessons": []}}
            m = instant.merge_riot(instant.load("3"), riot)
            self.assertTrue(m["complete"])
            self.assertEqual(m["deaths"][0]["zone"], "river")
        finally:
            instant.REPORT_DIR = old


if __name__ == "__main__":
    unittest.main()
