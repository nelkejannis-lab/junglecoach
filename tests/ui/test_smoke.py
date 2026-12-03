"""Click test: opens every view of the PC app in German and English in a real browser and checks for crashes,
broken text and the layout bugs we already had once (game window trapped in the glass panel, half-translated
English, raw HTML in labels, settings tabs). Skips when Playwright/Chromium isn't installed.

Game data: set JC_DDRAGON_DIR to a folder with championFull.json, item.json, runesReforged.json, item_de.json for an
offline run; otherwise it is downloaded from Data Dragon (CI)."""
import json
import os
import re
import socket
import sys
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

from jc import app, ddragon, i18n, learnings  # noqa: E402
from tests.test_learnings import build  # noqa: E402

GERMAN = re.compile(r"[äöüÄÖÜß]|\b(und|nicht|mit|gegen|keine|kein|für|noch|wird|deine|deiner|Sieg|Niederlage|Gegner|Tode|Spieler|"
                    r"Freunde|Rolle|Stärken|Dauer|Schaden|Nächstes|ansehen|erreicht|Ziele)\b")
BROKEN = re.compile(r"undefined|NaN|\[object Object\]|<span|</|class=")
DATA_ONLY = ("Viego: früher Invade möglich",)   # harness game data, not UI text


def _profile():
    now = time.time()
    games = [{"match_id": f"EUW1_{i}", "champion": "Graves" if i % 2 else "Viego", "name": "Graves", "pos": "JUNGLE", "role": "JUNGLE",
              "win": i % 3 != 1, "kills": 5, "deaths": 3 + i % 3, "assists": 7, "kda": "5/3/7", "kp": 58, "cs": 190, "cs_min": 6.2,
              "duration": 1800, "ended": now - i * 9000, "game_start": now - i * 9000, "queue": "Solo/Duo", "queue_id": 420,
              "items": [3071, 3047], "score": 5 + (i % 5) * .6, "remake": False, "gpm": 410, "dmg_share": .22, "vpm": 1.1, "obj_share": .34}
             for i in range(20)]
    return {"riot_id": "Gercool#EUW", "puuid": "me", "level": 312, "icon": 29, "has_more": False, "load_all": None,
            "ranks": {"solo": {"tier": "GOLD", "division": "II", "lp": 54, "wins": 61, "losses": 55, "winrate": 53}, "flex": None},
            "recent": {"games": 20, "wins": 13, "kda": 3.1, "kp": 58}, "roles": [{"role": "Jungle", "share": 90}],
            "masteries": [{"champion": "Graves", "name": "Graves", "level": 7, "points": 138190}], "champions": [], "games": games}


def _review():
    m1, t1 = build("BOTTOM", me={"deaths": 9}, deaths=(200, 400, 700, 900, 1100, 1300, 1500, 1600, 1700))
    m2, t2 = build("BOTTOM", me={"deaths": 2, "challenges": {"controlWardsPlaced": 3, "soloKills": 2}}, deaths=(900, 1500))
    l1, l2 = learnings.game_learnings(m1, t1, "me"), learnings.game_learnings(m2, t2, "me")
    now = time.time()
    others = [{"match_id": "EUW1_A", "champion": "Jinx", "role": "BOTTOM", "win": False, "kda": "4/9/6", "enemy": "Caitlyn", "duration": 1800,
               "game_start": now - 9000, "stats": {"cs10": 58, "kp": 47, "dmg_share": 21, "dpm": 610, "gpm": 398, "vpm": .8, "cw": 2}, "learnings": l1},
              {"match_id": "EUW1_B", "champion": "Jinx", "role": "BOTTOM", "win": True, "kda": "6/2/8", "enemy": "Caitlyn", "duration": 1800,
               "game_start": now - 600, "stats": {"cs10": 66, "kp": 58, "dmg_share": 27, "dpm": 690, "gpm": 430, "vpm": .9, "cw": 3}, "learnings": l2,
               "deaths": [{"t": 905, "zone": "jungle_enemy", "zone_de": "im Gegner-Jungle", "zone_en": "in the enemy jungle", "enemies": 3,
                           "killer": "Viego", "lvl_diff": -2, "cost": ["Drache"], "cost_en": ["Dragon"], "severity": 3,
                           "lesson": "Im Gegner-Jungle nur mit Prio deiner Lanes und Sicht.", "lesson_en": "Only enter the enemy jungle with lane priority and vision.", "wp": -9.4}],
               "board": {"mins": 31, "players": [{"team": 100 if i < 5 else 200, "me": i == 2, "champ": c, "name": f"Player{i}", "role": r,
                          "k": 3 + i % 4, "d": 2 + i % 3, "a": 5, "cs": 180 + i * 7, "dmg": 14000 + i * 900, "gold": 10000 + i * 300, "vis": 20 + i,
                          "score": [7.8, 6.1, 6.6, 5.2, 4.9, 6.9, 5.5, 4.1, 3.6, 5.0][i], "badge": {0: "MVP", 5: "ACE"}.get(i), "rank": i + 1}
                         for i, (c, r) in enumerate(zip(["Darius", "Graves", "Jinx", "Ahri", "Lulu", "Aatrox", "Viego", "Orianna", "Kaisa", "Nautilus"],
                                                        ["TOP", "JUNGLE", "BOTTOM", "MIDDLE", "UTILITY"] * 2))],
                         "teams": [{"team": 100, "win": True, "mine": True, "kills": 24, "gold": 58000, "dmg": 88000, "vis": 120,
                                    "obj": {"tower": 8, "dragon": 3, "horde": 4, "riftHerald": 1, "baron": 1, "inhibitor": 1}},
                                   {"team": 200, "win": False, "mine": False, "kills": 15, "gold": 49000, "dmg": 71000, "vis": 98,
                                    "obj": {"tower": 3, "dragon": 1, "horde": 2, "riftHerald": 0, "baron": 0, "inhibitor": 0}}]}}]
    learnings.follow_up([{"start": g["game_start"], "role": g["role"], "learnings": g["learnings"]} for g in others])
    return {"games": [], "other_games": others, "account": "Gercool#EUW", "summary": {"tips": []}}


def _gamedata():
    d = os.environ.get("JC_DDRAGON_DIR")
    if d:
        rd = lambda n: json.load(open(os.path.join(d, n), encoding="utf-8"))
        return ddragon.GameData(raw={"champion": rd("championFull.json"), "item": rd("item.json"), "runes": rd("runesReforged.json"),
                                     "item_disp": rd("item_de.json")}, version="16.23.1")
    return ddragon.GameData()


class FakeLCU:
    def phase(self):
        return "None"

    def get(self, p):
        return None


@unittest.skipIf(sync_playwright is None, "playwright not installed")
class UiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.save_config = lambda cfg: None          # never write config.json from a test
        app.run_review = lambda cfg: None           # no Riot calls from a test
        app.check_account = lambda cfg, rid, plat: {"ok": True, "rid": rid, "plat": plat, "puuid": "p-" + rid}
        app.account_rank = lambda cfg, a: {"tier": "GOLD", "div": "II", "lp": 54, "wins": 10, "losses": 8}
        app.ranks_of = lambda cfg, ids, plat=None: {p: {"tier": ["GOLD", "EMERALD", "MASTER"][i % 3], "div": "IV", "lp": 230} for i, p in enumerate(ids)}
        app.STATE.update({"phase": "None", "review": _review()})
        cfg = {"meta_bracket": "all", "riot_id": "Gercool#EUW", "server_url": "", "main_role": "JUNGLE", "champion_pool": ["Graves", "Viego", "Lee Sin"]}
        s = socket.socket(); s.bind(("127.0.0.1", 0)); cls.port = s.getsockname()[1]; s.close()
        try:
            gd = _gamedata()
        except Exception as e:  # pragma: no cover - offline without JC_DDRAGON_DIR
            raise unittest.SkipTest(f"no game data: {e}")
        cls.srv = ThreadingHTTPServer(("127.0.0.1", cls.port), app.make_handler(gd, cfg, FakeLCU()))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.pw = sync_playwright().start()
        exe = os.environ.get("CHROME_PATH")
        try:
            cls.browser = cls.pw.chromium.launch(executable_path=exe, args=["--no-sandbox"]) if exe else cls.pw.chromium.launch()
        except Exception as e:  # pragma: no cover - no browser installed
            cls.pw.stop()
            raise unittest.SkipTest(f"no chromium: {e}")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.srv.shutdown()

    def page(self, lang):
        i18n.LANG["code"] = lang
        pg = self.browser.new_page(viewport={"width": 1600, "height": 1000})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        prof = json.dumps(_profile())
        pg.route("**/api/profile*", lambda r: r.fulfill(status=200, content_type="application/json", body=prof))
        pg.route(re.compile(r"^https?://(?!127\.0\.0\.1).*"), lambda r: r.abort())   # no internet needed
        pg.goto(f"http://127.0.0.1:{self.port}/")
        pg.wait_for_timeout(1500)
        pg.evaluate(f"setLang('{lang}')")
        pg.wait_for_timeout(800)
        return pg, errs

    def text(self, pg):
        return pg.evaluate("document.getElementById('main').innerText")

    def check_views(self, lang):
        pg, errs = self.page(lang)
        for v in ["coach", "select", "live", "analyse", "analyse:deaths", "analyse:clips", "profile", "ranked", "friends", "settings",
                  "settings:select", "settings:ingame"]:
            if v.startswith("analyse:"):
                pg.evaluate(f"anTab='{v.split(':')[1]}'; render()")
            elif v.startswith("settings:"):
                pg.evaluate(f"setTab='{v.split(':')[1]}'; render()")
            else:
                pg.evaluate(f"go('{v}')")
            pg.wait_for_timeout(900)
            txt = self.text(pg)
            with self.subTest(lang=lang, view=v):
                self.assertTrue(txt.strip(), "empty view")
                bad = [ln for ln in txt.split("\n") if BROKEN.search(ln)]
                self.assertEqual(bad, [], "broken text")
                if lang == "en":
                    ger = [ln for ln in txt.split("\n") if GERMAN.search(ln) and ln.strip() not in DATA_ONLY]
                    self.assertEqual(ger, [], "German text in English mode")
        self.assertEqual(errs, [], "JavaScript errors")
        pg.close()

    def test_views_german(self):
        self.check_views("de")

    def test_views_english(self):
        self.check_views("en")

    def test_coaching_and_learning_loop_shown(self):
        pg, errs = self.page("de")
        pg.evaluate("go('analyse')")
        pg.wait_for_timeout(1200)
        txt = self.text(pg)
        self.assertIn("Coaching zu diesem Game", txt)
        self.assertIn("Ziele aus deinem Game davor", txt)
        self.assertIn("Score-Verlauf", txt)
        self.assertEqual(errs, [])
        pg.close()

    def test_game_window_covers_screen(self):
        pg, errs = self.page("de")
        pg.evaluate("go('profile')")
        pg.wait_for_timeout(1200)
        pg.evaluate("document.querySelector('.shell > main').scrollTop = 400; matchLoading = false; "
                    "matchData = {teams: [], learnings: null, coaching: false, error: 'Test'}; render()")
        pg.wait_for_timeout(600)
        box = pg.evaluate("(() => { const r = document.querySelector('.mmodal').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()")
        self.assertEqual(box, [0, 0, 1600, 1000], "game window must cover the whole screen, not sit inside the panel")
        self.assertEqual(pg.evaluate("getComputedStyle(document.querySelector('.shell > main')).backdropFilter"), "none")
        self.assertEqual(errs, [])
        pg.close()

    def test_settings_tabs_keep_all_fields(self):
        pg, errs = self.page("de")
        pg.evaluate("go('settings')")
        pg.wait_for_timeout(1000)
        for t in ("launcher", "select", "ingame"):
            pg.evaluate(f"setTab='{t}'; render()")
            pg.wait_for_timeout(300)
            self.assertTrue(pg.evaluate("!!document.getElementById('s_riot') && !!document.getElementById('s_bracket')"), t)
        self.assertEqual(errs, [])
        pg.close()

    def test_add_and_switch_smurf(self):
        pg, errs = self.page("de")
        pg.evaluate("go('settings')")
        pg.wait_for_timeout(1200)
        orig = pg.evaluate("acctData && acctData.main")
        pg.fill("#a_add", "MeinSmurf#EUW")
        pg.evaluate("addAcct()")
        pg.wait_for_timeout(1500)
        names = pg.evaluate("[...document.querySelectorAll('.acct b')].map(b => b.textContent)")
        self.assertIn("MeinSmurf", names)
        self.assertIn("Gold II · 54 LP", pg.inner_text(".accts"))
        pg.evaluate("putAccts(acctData.accounts, 'MeinSmurf#EUW')")
        pg.wait_for_timeout(800)
        self.assertEqual(pg.evaluate("acctData.main"), "MeinSmurf#EUW")
        pg.evaluate("go('analyse')")
        pg.wait_for_timeout(800)
        self.assertGreaterEqual(pg.evaluate("document.querySelectorAll('.aswitch .chip').length"), 2)
        pg.screenshot(path="/tmp/prev/accts_analyse.png")
        pg.evaluate("go('settings')")
        pg.wait_for_timeout(800)
        pg.screenshot(path="/tmp/prev/accts_settings.png")
        pg.evaluate(f"putAccts(acctData.accounts.filter(a => a.rid !== 'MeinSmurf#EUW'), {orig!r})")   # restore for the other tests
        pg.wait_for_timeout(600)
        app.STATE["review"] = _review()   # the switch cleared the games – the other tests need them
        self.assertEqual(errs, [])
        pg.close()

    def test_postgame_summary_and_rank_chips(self):
        import time as _t
        pg, errs = self.page("de")
        pg.evaluate("go('analyse')")
        pg.wait_for_timeout(1500)
        mid = pg.evaluate("anAll(reviewData)[0].match_id")
        pg.evaluate("anAll(reviewData)[0].board.players.forEach((p, i) => p.puuid = 'pu' + i); render()")
        pg.wait_for_timeout(1500)
        chips = pg.evaluate("[...document.querySelectorAll('.btab .rk')].map(x => x.textContent)")
        self.assertIn("G4", chips)
        self.assertIn("M 230", chips)
        app.STATE["postgame"] = {"key": "t1", "at": _t.time(), "match_id": mid, "queue": 420, "champion": "Jinx",
                                 "champ_id": "Jinx", "kda": "4/9/6", "cs": 212, "game_time": "31:08"}
        pg.evaluate("localStorage.removeItem('moosi_pg_seen'); pgSeen = null; lastJson = ''; tick()")
        pg.wait_for_timeout(1500)
        txt = pg.inner_text(".pgm")
        self.assertIn("Sieg", txt)
        self.assertIn("Teuerster Tod", txt)
        pg.evaluate("pgClose()")
        pg.wait_for_timeout(300)
        self.assertEqual(pg.evaluate("document.querySelectorAll('.pgm').length"), 0)
        app.STATE.pop("postgame", None)
        self.assertEqual(errs, [])
        pg.close()


    def test_two_minute_review_creates_rule(self):
        import shutil, os
        from jc import lernen, paths
        pg, errs = self.page("de")
        pg.evaluate("go('coach')")
        pg.wait_for_timeout(2000)
        self.assertIn("2-MINUTEN-REVIEW", pg.inner_text("#main").upper())
        pg.evaluate("openReview()")
        pg.wait_for_timeout(500)
        pg.click(".rv-opt >> nth=0")
        pg.wait_for_timeout(1500)
        self.assertIn("DEINE REGEL", pg.inner_text(".rv-card").upper())
        self.assertTrue(lernen.active_rule(app.STATE["review"].get("account") or ""))
        shutil.rmtree(os.path.join(paths.DATA_DIR, "lernen"), ignore_errors=True)
        self.assertEqual(errs, [])
        pg.close()


if __name__ == "__main__":
    unittest.main()
