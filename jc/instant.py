"""Instant post-game report – computed the moment the game ends, without waiting for Riot's Match-v5.

Sources (both official / client-side, nothing hidden):
* the Live Client Data API (port 2999) – recorded while the game runs: kill feed + objective events with
  timestamps and a per-minute snapshot of every player's level, CS and item value (= what the Tab
  scoreboard shows);
* the League client's end-of-game stats block – right after the game: KDA, CS, gold, damage, vision …
  for all ten players.

From that a Match-v5-shaped `match` + `timeline` is built, so the SAME analysis code as for Riot data runs
on it (score 1-10, deaths with context, key moments, top 3 good/bad, win-probability curve). What is
missing until Riot's data arrives: positions (where a death happened) and real gold (item value is used).
When the Riot game is in, the report switches to Riot's deaths/board/learnings (`complete`).
"""
import json
import os
import threading
import time

from . import live as L
from .paths import DATA_DIR

REPORT_DIR = os.path.join(DATA_DIR, "reports")
KEEP = 60
_LOCK = threading.Lock()
POS = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
MONSTER = {"DragonKill": "DRAGON", "BaronKill": "BARON_NASHOR", "HeraldKill": "RIFTHERALD", "HordeKill": "HORDE",
           "AtakhanKill": "ATAKHAN"}
OBJ_KEY = {"DRAGON": "dragon", "ELDER_DRAGON": "dragon", "BARON_NASHOR": "baron", "RIFTHERALD": "riftHerald", "HORDE": "horde"}


def _pkey(p):
    return p.get("riotIdGameName") or p.get("summonerName") or p.get("championName") or "?"


class Tape:
    """Records one game from the Live Client API (fed every poll, ~2 s)."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.events, self.frames, self.players = {}, [], []
        self.me_name, self.start_wall, self.t, self.first_min, self.mode = None, None, 0.0, None, None

    def feed(self, gd, data):
        g = data.get("gameData") or {}
        t = float(g.get("gameTime") or 0)
        if t + 30 < self.t:          # a new game started
            self.reset()
        if self.start_wall is None:
            self.start_wall = time.time() - t
        self.t, self.mode = t, g.get("gameMode") or self.mode
        ap = data.get("activePlayer") or {}
        self.me_name = ap.get("riotIdGameName") or ap.get("summonerName") or self.me_name
        players = data.get("allPlayers") or []
        if players:
            self.players = players
        for e in (data.get("events") or {}).get("Events") or []:
            self.events[e.get("EventID", len(self.events))] = e
        m = int(t // 60)
        if self.first_min is None:
            self.first_min = m
        if players and len(self.frames) <= m:
            snap = self._snap(gd, players)
            while len(self.frames) <= m:   # minutes before Moosi joined: ramp up from 0 (rough, flagged)
                i = len(self.frames)
                f = 1.0 if i >= self.first_min else (i / max(1, self.first_min))
                self.frames.append({k: {"level": max(1, round(v["level"] * f)), "cs": round(v["cs"] * f),
                                        "gold": round(v["gold"] * f)} for k, v in snap.items()})
        if players and self.frames:   # current minute stays fresh until the next one starts
            self.frames[-1] = self._snap(gd, players)

    @staticmethod
    def _snap(gd, players):
        return {_pkey(p): {"level": p.get("level", 1), "cs": (p.get("scores") or {}).get("creepScore", 0),
                           "gold": L.item_gold(gd, p)} for p in players}

    @property
    def usable(self):
        return len(self.players) >= 2 and self.t >= 5 * 60

    # ------------------------------------------------------------ Match-v5 shaped output
    def to_match(self, gd, eog=None, match_id=None, queue=None):
        E = parse_eog(eog)
        players = sorted(self.players, key=lambda p: 0 if p.get("team") == "ORDER" else 1)
        parts, name2pid, key2pid = [], {}, {}
        end_ev = next((e for e in self.events.values() if e.get("EventName") == "GameEnd"), None)
        dur = int((E or {}).get("duration") or self.t)
        me_puuid = None
        for i, p in enumerate(players, 1):
            team = 100 if p.get("team") == "ORDER" else 200
            ch = L._champ(gd, p)
            e = (E or {}).get("by_champ", {}).get(int(ch["key"])) if ch and E else None
            sc = p.get("scores") or {}
            is_me = self.me_name in L._names(p)
            puuid = (e or {}).get("puuid") or ("me" if is_me else f"x{i}")
            if is_me:
                me_puuid = puuid
            pos = "JUNGLE" if L._is_jungler(p) else (p.get("position") or "").upper()
            win = None
            if E and E.get("win_team") is not None:
                win = team == E["win_team"]
            parts.append({
                "participantId": i, "puuid": puuid, "teamId": team, "teamPosition": pos if pos in POS else "",
                "championName": ch["id"] if ch else p.get("championName"),
                "riotIdGameName": p.get("riotIdGameName") or p.get("summonerName") or "",
                "kills": e["k"] if e else sc.get("kills", 0), "deaths": e["d"] if e else sc.get("deaths", 0),
                "assists": e["a"] if e else sc.get("assists", 0),
                "totalMinionsKilled": e["cs"] if e else sc.get("creepScore", 0), "neutralMinionsKilled": 0,
                "goldEarned": e["gold"] if e and e.get("gold") else L.item_gold(gd, p),
                "totalDamageDealtToChampions": (e or {}).get("dmg", 0),
                "visionScore": round((e or {}).get("vision") if (e or {}).get("vision") is not None else sc.get("wardScore", 0)),
                "damageDealtToObjectives": (e or {}).get("obj", 0),
                "totalHealsOnTeammates": (e or {}).get("heal", 0), "totalDamageShieldedOnTeammates": (e or {}).get("shield", 0),
                "win": win, "_team_name": p.get("team")})
            for n in L._names(p):
                name2pid[n] = i
            key2pid[_pkey(p)] = i
        by_pid = {p["participantId"]: p for p in parts}
        me = next((p for p in parts if p["puuid"] == me_puuid), parts[0] if parts else None)
        if me and me["win"] is None and end_ev:   # no end-of-game block: the GameEnd event knows the result
            mine = (end_ev.get("Result") or "").lower().startswith("win")
            for p in parts:
                p["win"] = mine if p["teamId"] == me["teamId"] else not mine
        # ---- events -> Match-v5 events
        evs, obj_proxy = [], {}
        teams = {100: {k: 0 for k in ("tower", "dragon", "horde", "riftHerald", "baron", "inhibitor", "champion")},
                 200: {k: 0 for k in ("tower", "dragon", "horde", "riftHerald", "baron", "inhibitor", "champion")}}
        for e in sorted(self.events.values(), key=lambda x: x.get("EventTime", 0)):
            ts = int(float(e.get("EventTime", 0)) * 1000)
            name = e.get("EventName")
            killer = name2pid.get(e.get("KillerName"))
            if name == "ChampionKill":
                victim = name2pid.get(e.get("VictimName"))
                if not victim:
                    continue
                ass = [name2pid[a] for a in e.get("Assisters") or [] if a in name2pid]
                evs.append({"type": "CHAMPION_KILL", "timestamp": ts, "killerId": killer or 0, "victimId": victim,
                            "assistingParticipantIds": ass})
                if killer:
                    teams[by_pid[killer]["teamId"]]["champion"] += 1
            elif name in MONSTER:
                mt = MONSTER[name]
                if name == "DragonKill" and (e.get("DragonType") or "").lower() == "elder":
                    mt = "ELDER_DRAGON"
                kt = by_pid[killer]["teamId"] if killer else None
                evs.append({"type": "ELITE_MONSTER_KILL", "timestamp": ts, "monsterType": mt, "killerId": killer or 0,
                            "killerTeamId": kt})
                if kt and mt in OBJ_KEY:
                    teams[kt][OBJ_KEY[mt]] += 1
                if killer:
                    obj_proxy[killer] = obj_proxy.get(killer, 0) + 3
            elif name in ("TurretKilled", "InhibKilled"):
                what = str(e.get("TurretKilled") or e.get("InhibKilled") or "")
                lost = 100 if "_T1_" in what else 200 if "_T2_" in what else None
                if lost is None:
                    continue
                inhib = name == "InhibKilled"
                evs.append({"type": "BUILDING_KILL", "timestamp": ts, "teamId": lost, "killerId": killer or 0,
                            "buildingType": "INHIBITOR_BUILDING" if inhib else "TOWER_BUILDING"})
                teams[300 - lost]["inhibitor" if inhib else "tower"] += 1
                for a in [killer] + [name2pid[x] for x in e.get("Assisters") or [] if x in name2pid]:
                    if a:
                        obj_proxy[a] = obj_proxy.get(a, 0) + 2
        if not E or not E.get("has_obj"):   # no objective damage from the client: share of objectives taken
            for p in parts:
                p["damageDealtToObjectives"] = obj_proxy.get(p["participantId"], 0) * 1000
        # ---- frames
        frames = []
        n_min = max(len(self.frames), 1)
        for m in range(n_min + 1):
            fr = self.frames[min(m, len(self.frames) - 1)] if self.frames else {}
            pf = {str(key2pid[k]): {"level": v["level"], "minionsKilled": v["cs"], "jungleMinionsKilled": 0,
                                    "totalGold": v["gold"], "xp": 0} for k, v in fr.items() if k in key2pid}
            ts = min(m * 60000, dur * 1000)
            frames.append({"timestamp": ts, "participantFrames": pf,
                           "events": [x for x in evs if (m - 1) * 60000 < x["timestamp"] <= m * 60000 or (m == 0 and x["timestamp"] <= 0)
                                      or (m == n_min and x["timestamp"] > m * 60000)]})
        team_list = [{"teamId": t, "win": next((p["win"] for p in parts if p["teamId"] == t), None),
                      "objectives": {k: {"kills": v} for k, v in teams[t].items()}} for t in (100, 200)]
        for p in parts:
            p.pop("_team_name", None)
        match = {"metadata": {"matchId": match_id or "LIVE"},
                 "info": {"participants": parts, "teams": team_list, "gameDuration": dur, "queueId": queue,
                          "gameMode": (E or {}).get("mode") or self.mode or "CLASSIC",
                          "gameStartTimestamp": int((self.start_wall or time.time()) * 1000)}}
        return match, {"info": {"frames": frames}}, me_puuid


def parse_eog(eog):
    """League client end-of-game stats block -> {by_champ: {champKey: {...}}, win_team, duration}. Defensive:
    the block is undocumented, so every field is optional."""
    if not isinstance(eog, dict) or not eog.get("teams"):
        return None
    S = lambda st, *ks: next((st[k] for k in ks if isinstance(st.get(k), (int, float))), None)
    out, win_team, has_obj = {}, None, False
    for t in eog.get("teams") or []:
        tid = t.get("teamId")
        if t.get("isWinningTeam") and tid in (100, 200):
            win_team = tid
        for p in t.get("players") or []:
            st = p.get("stats") or {}
            ck = p.get("championId")
            if not isinstance(ck, int):
                continue
            obj = S(st, "TOTAL_DAMAGE_DEALT_TO_OBJECTIVES", "TOTAL_DAMAGE_DEALT_TO_BUILDINGS")
            has_obj = has_obj or bool(obj)
            out[ck] = {"puuid": p.get("puuid") or None, "k": S(st, "CHAMPIONS_KILLED") or 0, "d": S(st, "NUM_DEATHS") or 0,
                       "a": S(st, "ASSISTS") or 0,
                       "cs": (S(st, "MINIONS_KILLED") or 0) + (S(st, "NEUTRAL_MINIONS_KILLED") or 0),
                       "gold": S(st, "GOLD_EARNED"), "dmg": S(st, "TOTAL_DAMAGE_DEALT_TO_CHAMPIONS") or 0,
                       "vision": S(st, "VISION_SCORE"), "obj": obj or 0,
                       "heal": S(st, "TOTAL_HEAL_ON_TEAMMATES") or 0, "shield": S(st, "TOTAL_DAMAGE_SHIELDED_ON_TEAMMATES") or 0}
    if not out:
        return None
    return {"by_champ": out, "win_team": win_team, "has_obj": has_obj,
            "duration": eog.get("gameLength") or None, "mode": eog.get("gameMode")}


# ------------------------------------------------------------------ the report
def build(tape, gd, eog=None, match_id=None, queue=None, key=None, account=None, extra=None):
    """Everything the report page shows, from the tape (+ end-of-game block)."""
    from . import winprob
    from .review import _board, _deaths, _hl
    match, tl, me_puuid = tape.to_match(gd, eog, match_id, queue)
    info = match["info"]
    me = next((p for p in info["participants"] if p["puuid"] == me_puuid), None)
    if not me:
        return None
    dur = info["gameDuration"]
    try:
        wp = [round(100 * winprob.at(match, tl, me["teamId"], m * 60000)) for m in range(0, dur // 60 + 1)]
    except Exception:  # noqa: BLE001
        wp = []
    board = _board(match, me_puuid)
    for p in (board or {}).get("players", []):
        if p.get("puuid") in ("me",) or str(p.get("puuid") or "").startswith("x"):
            p["puuid"] = None   # placeholder ids – no rank lookup
    try:
        from .learnings import game_learnings
        learn = game_learnings(match, tl, me_puuid)
        # the client has no control-ward count, and damage only with the end-of-game block: never judge on a 0 we don't know
        unknown = {"cw"} | (set() if parse_eog(eog) else {"dmg"})
        if learn:
            for k in ("good", "bad"):
                learn[k] = [x for x in learn.get(k) or [] if x.get("key") not in unknown]
            learn["lessons"] = [x for x in learn.get("lessons") or [] if x.get("from") not in unknown]
    except Exception:  # noqa: BLE001
        learn = None
    try:
        from .meta import metrics_of
        stats = metrics_of(me, dur)
        if not parse_eog(eog):
            stats.pop("dpm", None)   # no damage numbers without the end-of-game block
    except Exception:  # noqa: BLE001
        stats = {}
    opp = next((p for p in info["participants"] if p["teamId"] != me["teamId"] and me["teamPosition"]
                and p["teamPosition"] == me["teamPosition"]), None)
    hl = _hl(match, tl, me_puuid)
    try:   # more key moments on the page than in the analysis list
        from .lernen import highlights
        hl = highlights(match, tl, me_puuid, top=8)
    except Exception:  # noqa: BLE001
        pass
    rep = {"key": str(key or match_id or int(time.time())), "match_id": match_id, "at": time.time(),
           "game_start": tape.start_wall, "duration": dur, "queue": queue, "account": account,
           "champion": me["championName"], "role": me["teamPosition"] or None, "win": me["win"],
           "kda": f"{me['kills']}/{me['deaths']}/{me['assists']}", "cs": me["totalMinionsKilled"],
           "enemy": opp["championName"] if opp else None, "board": board, "deaths": _deaths(match, tl, me_puuid),
           "highlights": hl, "learnings": learn, "stats": stats, "wp_series": wp,
           "source": "client+eog" if parse_eog(eog) else "client", "partial_start": (tape.first_min or 0) >= 2,
           "complete": False}
    rep.update(extra or {})
    return rep


def path(key):
    return os.path.join(REPORT_DIR, "".join(c for c in str(key) if c.isalnum() or c in "_-") + ".json")


def save(rep):
    with _LOCK:
        os.makedirs(REPORT_DIR, exist_ok=True)
        with open(path(rep["key"]), "w", encoding="utf-8") as f:
            json.dump(rep, f)
        files = sorted((os.path.join(REPORT_DIR, x) for x in os.listdir(REPORT_DIR) if x.endswith(".json")),
                       key=os.path.getmtime, reverse=True)
        for old in files[KEEP:]:
            try:
                os.remove(old)
            except OSError:
                pass


def load(key):
    try:
        with open(path(key), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def list_reports(limit=30):
    try:
        files = sorted((os.path.join(REPORT_DIR, x) for x in os.listdir(REPORT_DIR) if x.endswith(".json")),
                       key=os.path.getmtime, reverse=True)[:limit]
    except OSError:
        return []
    out = []
    for fp in files:
        try:
            with open(fp, encoding="utf-8") as f:
                r = json.load(f)
            out.append({k: r.get(k) for k in ("key", "match_id", "at", "champion", "win", "kda", "queue", "complete", "game_start")})
        except (OSError, ValueError):
            pass
    return out


def by_match(match_id):
    if not match_id:
        return None
    for r in list_reports(KEEP):
        if r.get("match_id") == match_id:
            return load(r["key"])
    return None


def merge_riot(rep, game):
    """Riot's game is in: take its positions-based deaths, board (real puuids, objective damage) and coaching."""
    if not game:
        return rep
    for k in ("deaths", "highlights", "board", "stats", "win", "kda", "enemy", "role", "duration"):
        if game.get(k) not in (None, [], {}):
            rep[k] = game[k]
    rep["learnings"] = game.get("learnings") or ((game.get("deep") or {}).get("learnings")) or rep.get("learnings")
    if game.get("deep"):
        rep["deep"] = game["deep"]
    rep["complete"] = True
    return rep
