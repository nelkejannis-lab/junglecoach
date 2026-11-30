import unittest

from jc import learnings

POS = ["TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY"]


def build(me_pos="BOTTOM", me=None, win=False, minutes=30, lead=None, my_gold_step=380, opp_gold_step=430, deaths=()):
    parts = []
    for i in range(1, 11):
        t = 100 if i <= 5 else 200
        p = {"puuid": "me" if i == POS.index(me_pos) + 1 else f"p{i}", "participantId": i, "teamId": t,
             "teamPosition": POS[(i - 1) % 5], "championName": f"C{i}", "win": win if t == 100 else not win,
             "kills": 4, "deaths": 4, "assists": 6, "totalMinionsKilled": 200, "neutralMinionsKilled": 10,
             "totalDamageDealtToChampions": 20000, "damageDealtToObjectives": 6000, "goldEarned": 11000,
             "visionScore": 25, "challenges": {"controlWardsPlaced": 2}}
        parts.append(p)
    mine = next(p for p in parts if p["puuid"] == "me")
    mine.update(me or {})
    me_id, opp_id = mine["participantId"], mine["participantId"] + 5

    def frame(m):
        pf = {}
        for i in range(1, 11):
            g = 500 + 400 * m
            if i == me_id:
                g = 500 + my_gold_step * m
            if i == opp_id:
                g = 500 + opp_gold_step * m
            pf[str(i)] = {"totalGold": g, "minionsKilled": 7 * m, "jungleMinionsKilled": 0}
        if lead:   # team 100 gets a big lead that disappears later
            for i in range(1, 6):
                pf[str(i)]["totalGold"] += lead(m) // 5
        return {"participantFrames": pf, "events": []}
    frames = [frame(m) for m in range(minutes + 1)]
    for t in deaths:
        frames[min(minutes, int(t // 60) + 1)]["events"].append(
            {"type": "CHAMPION_KILL", "timestamp": int(t * 1000), "victimId": me_id, "killerId": opp_id, "assistingParticipantIds": [opp_id - 1], "bounty": 300})
    match = {"info": {"participants": parts, "gameDuration": minutes * 60, "queueId": 420, "gameMode": "CLASSIC"}}
    return match, {"info": {"frames": frames}}


class LearningsTests(unittest.TestCase):
    def test_adc_bad_game(self):
        lead = lambda m: 4000 if 15 <= m <= 20 else -2000 if m > 25 else 0
        m, tl = build("BOTTOM", me={"totalMinionsKilled": 150, "deaths": 9, "challenges": {"controlWardsPlaced": 2}},
                      lead=lead, deaths=(200, 400, 700, 900, 1100, 1300, 1500, 1600, 1700))
        r = learnings.game_learnings(m, tl, "me")
        keys = [b["key"] for b in r["bad"]]
        self.assertLessEqual(len(r["bad"]), 3)
        self.assertIn("throw", keys)            # 4k lead at min 15 and still lost
        self.assertIn("surv", keys)
        self.assertTrue(all("CC" not in b["why"] + b["lesson"] for b in r["bad"]))   # ADCs are never judged on CC
        self.assertEqual(len(r["lessons"]), 3)
        self.assertTrue(r["lessons"][0]["text"].startswith("Nächstes Game"))
        for b in r["bad"]:
            self.assertTrue(b["why"] and b["title"])

    def test_lane_lost_reported_with_gold(self):
        m, tl = build("MIDDLE", my_gold_step=330, opp_gold_step=430)
        r = learnings.game_learnings(m, tl, "me")
        lane = next(b for b in r["bad"] if b["key"] == "lane")
        self.assertIn("-1500 Gold bei Min 15", lane["why"])

    def test_support_not_judged_on_farm(self):
        m, tl = build("UTILITY", me={"totalMinionsKilled": 20, "visionScore": 80, "deaths": 2, "assists": 18}, win=True)
        r = learnings.game_learnings(m, tl, "me")
        self.assertNotIn("farm", [x["key"] for x in r["good"] + r["bad"]])
        self.assertIn("vis", [g["key"] for g in r["good"]])
        self.assertIn("surv", [g["key"] for g in r["good"]])

    def test_works_without_timeline_and_skips_other_modes(self):
        m, _ = build("TOP")
        r = learnings.game_learnings(m, None, "me")
        self.assertFalse(r["timeline"])
        self.assertNotIn("lane", [x["key"] for x in r["good"] + r["bad"]])
        m["info"]["gameMode"] = "ARAM"
        self.assertIsNone(learnings.game_learnings(m, None, "me"))


if __name__ == "__main__":
    unittest.main()


class LearningsJsTests(unittest.TestCase):
    def test_js_matches_python(self):
        import json, os, shutil, subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node missing")
        html = open(os.path.join(os.path.dirname(__file__), "..", "server", "public", "m", "index.html"), encoding="utf-8").read()
        consts = html[html.index("const GS_Q = "):html.index("const GS_W = ")]
        a = html.index("const LRN_CS10 = ")
        b = html.index("\n}\n", html.index("function gameLearnings(")) + 3
        lead = lambda m: 4000 if 15 <= m <= 20 else -2000 if m > 25 else 0
        cases = [
            build("BOTTOM", me={"totalMinionsKilled": 150, "deaths": 9, "challenges": {"controlWardsPlaced": 2, "soloKills": 3}}, lead=lead,
                  deaths=(200, 400, 700, 900, 1100, 1300, 1500, 1600, 1700)),
            build("MIDDLE", my_gold_step=330, opp_gold_step=430),
            build("UTILITY", me={"totalMinionsKilled": 20, "visionScore": 80, "deaths": 2, "assists": 18}, win=True),
            build("JUNGLE", me={"neutralMinionsKilled": 190, "totalMinionsKilled": 20, "damageDealtToObjectives": 30000,
                                "challenges": {"enemyJungleMonsterKills": 20, "epicMonsterSteals": 1, "controlWardsPlaced": 0}}, win=True,
                  lead=lambda m: -4000 if 10 <= m <= 14 else 3000 if m > 25 else 0),
            build("TOP", minutes=24, me={"deaths": 1, "challenges": {"turretPlatesTaken": 5, "soloKills": 2}}, my_gold_step=480),
        ]
        cases.append((cases[1][0], None))
        js = consts + html[a:b] + f"\nconst C = {json.dumps(cases)};\nconsole.log(JSON.stringify(C.map(([m, t]) => gameLearnings(m, t, 'me'))));"
        out = json.loads(subprocess.run([node, "-"], input=js, capture_output=True, text=True, encoding="utf-8", check=True).stdout)
        # the learning-loop fields (targets, metrics, version) are PC-only: the phone has no timeline history to follow up
        loop = {"s", "check"}
        strip = lambda r: {**{k: v for k, v in r.items() if k not in ("metrics", "v")},
                           "good": [{k: v for k, v in x.items() if k not in loop} for x in r["good"]],
                           "bad": [{k: v for k, v in x.items() if k not in loop} for x in r["bad"]],
                           "lessons": [{k: v for k, v in x.items() if k != "check"} for x in r["lessons"]]}
        for (m, t), j in zip(cases, out):
            self.assertEqual(strip(learnings.game_learnings(m, t, "me")), strip(j))


class FollowUpTests(unittest.TestCase):
    def test_targets_of_previous_game_are_checked(self):
        m1, t1 = build("BOTTOM", me={"deaths": 9}, deaths=(200, 400, 700, 900, 1100, 1300, 1500, 1600, 1700))
        m2, t2 = build("BOTTOM", me={"deaths": 2}, deaths=(900, 1500))
        l1, l2 = learnings.game_learnings(m1, t1, "me"), learnings.game_learnings(m2, t2, "me")
        self.assertTrue(any(les["check"] for les in l1["lessons"]))
        learnings.follow_up([{"start": 2, "role": "BOTTOM", "learnings": l2}, {"start": 1, "role": "BOTTOM", "learnings": l1}])
        fu = l2["followup"]
        self.assertIsNotNone(fu)
        deaths = next(i for i in fu["items"] if i["metric"] == "Tode")
        self.assertTrue(deaths["ok"])
        self.assertEqual(deaths["actual"], "2")
        self.assertTrue(deaths["target"].startswith("≤ "))
        self.assertEqual(deaths["streak"], 1)
        self.assertIsNone(l1.get("followup"))   # first game has nothing to follow up

    def test_other_roles_are_not_mixed(self):
        m1, t1 = build("BOTTOM", me={"deaths": 9}, deaths=(200, 400, 700, 900, 1100, 1300, 1500, 1600, 1700))
        m2, t2 = build("UTILITY", me={"deaths": 9})
        l1, l2 = learnings.game_learnings(m1, t1, "me"), learnings.game_learnings(m2, t2, "me")
        learnings.follow_up([{"start": 1, "role": "BOTTOM", "learnings": l1}, {"start": 2, "role": "UTILITY", "learnings": l2}])
        self.assertIsNone(l2.get("followup"))

    def test_check_semantics(self):
        self.assertTrue(learnings.check_ok({"m": "deaths", "op": "<=", "v": 4}, {"deaths": 4}))
        self.assertFalse(learnings.check_ok({"m": "csm", "op": ">=", "v": 6.6}, {"csm": 5.9}))
        self.assertIsNone(learnings.check_ok({"m": "threw", "op": "<=", "v": 0}, {"threw": None}))
