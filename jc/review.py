"""Post-game jungle review via the official Riot API (match-v5 timeline).

Needs a Riot API key (developer.riotgames.com) in config.json.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from .gamescore import SR_QUEUES, is_ranked

REGION_ROUTING = {"euw1": "europe", "eun1": "europe", "tr1": "europe", "ru": "europe",
                  "na1": "americas", "br1": "americas", "la1": "americas", "la2": "americas",
                  "kr": "asia", "jp1": "asia", "oc1": "sea", "sg2": "sea", "tw2": "sea", "vn2": "sea"}


class RiotKeyError(RuntimeError):
    pass


class RiotNotFound(RuntimeError):
    pass


class RiotAPI:
    """key = own Riot API key (developer mode) or "jc:<session token>@<server url>" (normal mode:
    all requests go through the Jungle Coach server, which holds the production key)."""

    def __init__(self, key, platform="euw1"):
        self.key = key or ""
        self.platform = platform
        self.routing = REGION_ROUTING.get(platform, "europe")
        self.proxy = None
        if self.key.startswith("jc:") and "@" in self.key:
            token, server = self.key[3:].split("@", 1)
            self.proxy = (token, server.rstrip("/"))

    def get_platform(self, path, params=None):
        return self.get(path, params, host=self.platform)

    def get(self, path, params=None, host=None):
        if self.proxy:
            url = f"{self.proxy[1]}/riot/{host or self.routing}{path}"
        else:
            url = f"https://{host or self.routing}.api.riotgames.com{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/json", "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
                   "Accept-Charset": "application/x-www-form-urlencoded; charset=UTF-8",
                   "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JungleCoach/1.0 (+https://github.com/nelkejannis-lab/junglecoach)"}
        if self.proxy:
            headers["Authorization"] = f"Bearer {self.proxy[0]}"
        else:
            headers["X-Riot-Token"] = self.key
        for _ in range(4):
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code == 429:  # rate limit: wait as told
                    time.sleep(int(e.headers.get("Retry-After", "5")) + 1)
                    continue
                raw = b""
                try:
                    raw = e.read()
                    detail = json.loads(raw.decode("utf-8")).get("status", {}).get("message", "")
                except Exception:
                    detail = raw.decode("utf-8", "replace").strip()[:120]
                where = path.split("?")[0]
                if self.proxy and e.code == 401:
                    raise RiotKeyError("Nicht angemeldet oder Sitzung abgelaufen – bitte in den Einstellungen neu anmelden.")
                if self.proxy and e.code == 502 and detail == "server riot key rejected":
                    raise RiotKeyError("Der Riot-Key auf dem Moosi-Server ist abgelaufen – Riot-Daten sind gleich wieder da, "
                                       "sobald er erneuert ist. Alternativ eigenen Key in den Einstellungen eintragen.")
                if e.code in (401, 403):
                    raise RiotKeyError(f"Riot lehnt den API Key ab ({e.code}{': ' + detail if detail else ''}). "
                                       "Dev-Keys laufen nach 24 h ab und werden ungültig, sobald du auf "
                                       "developer.riotgames.com einen neuen erzeugst. Aktuellen Key in den "
                                       "Einstellungen eintragen.")
                if e.code == 404:
                    raise RiotNotFound(f"Nicht gefunden: {where}")
                raise RuntimeError(f"Riot API Fehler {e.code} bei {where}{': ' + detail if detail else ''}")
        raise RuntimeError("Riot API Rate-Limit – später erneut versuchen.")


def _side(x, y):
    # Blue base bottom-left, red top-right. Above the diagonal = top side.
    return "Top-Seite" if y > x else "Bot-Seite"


MAP_MAX = 14870


def region(x, y, my_team=100):
    """Readable map area for a position. Blue (team 100) base = bottom-left."""
    if x < 4200 and y < 4200:
        return "Base Blau" if my_team != 100 else "eigene Base"
    if x > 10700 and y > 10700:
        return "Base Rot" if my_team == 100 else "eigene Base"
    if x < 2000 or y > 12900:
        return "Top-Lane"
    if y < 2000 or x > 12900:
        return "Bot-Lane"
    if abs(x - y) < 1300:
        return "Mid-Lane"
    if abs(x + y - MAP_MAX) < 1000:
        return "Fluss " + ("oben" if y > x else "unten")
    blue_half = x + y < MAP_MAX
    side = "Top-Seite" if y > x else "Bot-Seite"
    own = blue_half == (my_team == 100)
    return f"{'eigener' if own else 'gegnerischer'} Jungle {side}"


def review_match(match, timeline, puuid):
    info = match["info"]
    me = next(p for p in info["participants"] if p["puuid"] == puuid)
    if me.get("teamPosition") != "JUNGLE":
        return None
    pid, team = me["participantId"], me["teamId"]
    enemy_jg = next((p for p in info["participants"]
                     if p["teamId"] != team and p.get("teamPosition") == "JUNGLE"), None)
    pos_by_pid = {p["participantId"]: p.get("teamPosition") for p in info["participants"]}
    frames = timeline["info"]["frames"]

    def pf(minute, who):
        if minute < len(frames):
            return frames[minute]["participantFrames"].get(str(who), {})
        return {}

    sides = [_side(pf(m, pid).get("position", {}).get("x", 0), pf(m, pid).get("position", {}).get("y", 0))
             for m in range(2, 9) if pf(m, pid).get("position")]
    early_side = max(set(sides), key=sides.count) if sides else "?"

    ganks, deaths_early, objectives, first_action = [], 0, [], None
    for fr in frames:
        for ev in fr.get("events", []):
            ts = ev.get("timestamp", 0) / 1000
            if ev.get("type") == "CHAMPION_KILL" and ts < 14 * 60:
                involved = ev.get("killerId") == pid or pid in ev.get("assistingParticipantIds", [])
                if involved:
                    lane = pos_by_pid.get(ev.get("victimId"), "?")
                    ganks.append({"min": round(ts / 60, 1), "lane": lane})
                    first_action = first_action or round(ts / 60, 1)
                if ev.get("victimId") == pid and ts < 10 * 60:
                    deaths_early += 1
            if ev.get("type") == "ELITE_MONSTER_KILL" and ts < 20 * 60:
                mine = ev.get("killerTeamId") == team
                objectives.append({"min": round(ts / 60, 1), "type": ev.get("monsterType"),
                                   "sub": ev.get("monsterSubType"), "ours": mine})

    # ---- map replay: positions per minute + jungler-involved kills (with coordinates)
    def path(who):
        out = []
        for m in range(0, min(16, len(frames))):
            p = pf(m, who).get("position")
            if p:
                out.append({"min": m, "x": p["x"], "y": p["y"], "area": region(p["x"], p["y"], team)})
        return out
    ej_pid = enemy_jg["participantId"] if enemy_jg else None
    map_events = []
    for fr in frames:
        for ev in fr.get("events", []):
            ts = ev.get("timestamp", 0) / 1000
            if ev.get("type") != "CHAMPION_KILL" or ts >= 15 * 60 or not ev.get("position"):
                continue
            inv = {ev.get("killerId"), *ev.get("assistingParticipantIds", [])}
            who = "me" if pid in inv or ev.get("victimId") == pid else \
                  "enemy_jg" if ej_pid in inv or ev.get("victimId") == ej_pid else None
            if who:
                x, y = ev["position"]["x"], ev["position"]["y"]
                map_events.append({"min": round(ts / 60, 1), "x": x, "y": y, "who": who,
                                   "area": region(x, y, team),
                                   "result": "Kill" if (pid in inv or ej_pid in inv) else "Tod"})
    ej_path = path(ej_pid) if ej_pid else []
    appearances = [{"min": e["min"], "area": e["area"], "what": "Kill-Beteiligung" if e["result"] == "Kill" else "gestorben"}
                   for e in map_events if e["who"] == "enemy_jg"]
    early = [p["area"] for p in ej_path if 2 <= p["min"] <= 4]
    enemy_early = max(set(early), key=early.count) if early else "?"

    def diff(minute, key):
        if not enemy_jg:
            return None
        return pf(minute, pid).get(key, 0) - pf(minute, enemy_jg["participantId"]).get(key, 0)

    return {
        "match_id": match["metadata"]["matchId"], "champion": me["championName"],
        "enemy_jungler": enemy_jg["championName"] if enemy_jg else "?", "win": me["win"],
        "kda": f"{me['kills']}/{me['deaths']}/{me['assists']}",
        "jungle_cs_5": pf(5, pid).get("jungleMinionsKilled"),
        "gold_diff_10": diff(10, "totalGold"), "xp_diff_10": diff(10, "xp"),
        "early_side": early_side, "ganks_pre14": ganks, "first_action_min": first_action,
        "early_deaths": deaths_early,
        "enemy_jg_early_area": enemy_early, "enemy_jg_appearances": appearances,
        "replay": {"me": path(pid), "enemy_jg": ej_path, "events": map_events, "team": team},
        "objectives_pre20": {"ours": sum(o["ours"] for o in objectives),
                             "theirs": sum(not o["ours"] for o in objectives)},
    }


def _board(match, puuid):
    """Post-game scoreboard: all 10 players with the Moosi score (1-10, MVP/ACE) + team comparison and
    every objective of both sides."""
    try:
        from .gamescore import scores
        info = match.get("info", {})
        sc = scores(info)
        P = info.get("participants", [])
        me = next((p for p in P if p.get("puuid") == puuid), {})
        mins = max(1, info.get("gameDuration", 0) / 60)
        players = []
        for p in P:
            v = sc.get(p.get("puuid"), {})
            players.append({"team": p.get("teamId"), "me": p.get("puuid") == puuid, "champ": p.get("championName"), "puuid": p.get("puuid"),
                            "name": p.get("riotIdGameName") or p.get("summonerName") or "", "role": p.get("teamPosition"),
                            "k": p.get("kills", 0), "d": p.get("deaths", 0), "a": p.get("assists", 0),
                            "cs": p.get("totalMinionsKilled", 0) + p.get("neutralMinionsKilled", 0),
                            "dmg": p.get("totalDamageDealtToChampions", 0), "gold": p.get("goldEarned", 0),
                            "vis": p.get("visionScore", 0), "score": v.get("score"), "badge": v.get("badge"),
                            "rank": v.get("rank")})
        teams = []
        for t in info.get("teams", []):
            tid, ob = t.get("teamId"), t.get("objectives", {})
            mates = [x for x in players if x["team"] == tid]
            teams.append({"team": tid, "win": bool(t.get("win")), "mine": tid == me.get("teamId"),
                          "kills": sum(x["k"] for x in mates), "gold": sum(x["gold"] for x in mates),
                          "dmg": sum(x["dmg"] for x in mates), "vis": sum(x["vis"] for x in mates),
                          "obj": {k: (ob.get(k) or {}).get("kills", 0) for k in
                                  ("tower", "dragon", "horde", "riftHerald", "baron", "inhibitor")}})
        return {"players": players, "teams": teams, "mins": round(mins)}
    except Exception:  # noqa: BLE001
        return None


def _hl(match, timeline, puuid):
    try:
        from .lernen import highlights
        return highlights(match, timeline, puuid)
    except Exception:  # noqa: BLE001
        return []


def _tl_stats(match, timeline, me):
    """First clear, gold diff @10, ganks before 14 – compared with the crawler's benchmarks per champion/elo."""
    try:
        from .tlmetrics import per_player
        return per_player(match, timeline).get(me.get("participantId"), {}) if timeline else {}
    except Exception:  # noqa: BLE001
        return {}


def _deaths(match, timeline, puuid):
    try:
        from .deaths import death_context
        return death_context(match, timeline, puuid)
    except Exception:  # noqa: BLE001 - never lose a game because of the death analysis
        return []


def _mid_num(mid):
    try:
        return int(str(mid).rsplit("_", 1)[-1])
    except ValueError:
        return 0


def run(api_key, platform, riot_id, count=30, queue=None, progress=None, prev=None):
    """Analyses the recent ranked games: jungle games in depth (timeline), games in other roles
    with their detail values – so the coach sees everything you play.
    prev: the last result – games analysed before are reused, only new games are loaded."""
    from .deep import deep_analyze
    from .meta import metrics_of
    api = RiotAPI(api_key, platform)
    name, tag = riot_id.split("#", 1)
    acct = api.get(f"/riot/account/v1/accounts/by-riot-id/{urllib.parse.quote(name)}/{urllib.parse.quote(tag)}")
    puuid = acct["puuid"]
    if queue:
        ids = api.get(f"/lol/match/v5/matches/by-puuid/{puuid}/ids", {"queue": queue, "count": count})
    else:   # solo, flex and normal games on Summoner's Rift – the latest game must always show up
        ids = []
        for typ in ("ranked", "normal"):
            try:
                ids += api.get(f"/lol/match/v5/matches/by-puuid/{puuid}/ids", {"type": typ, "count": count})
            except Exception:  # noqa: BLE001
                pass
        ids = sorted(dict.fromkeys(ids), key=_mid_num, reverse=True)[:count]
    skipped = set((prev or {}).get("skipped", []))   # ARAM, remakes … – never downloaded twice
    ids = [m for m in ids if m not in skipped]
    known = {}
    for g in (prev or {}).get("games", []):
        lv = ((g.get("deep") or {}).get("learnings") or {"v": 3}).get("v", 0)
        if g.get("match_id") and g.get("stats") and (g.get("deep") or {}).get("v", 1) >= 5 and lv >= 3 and "highlights" in g:  # older analyses are redone once (learning loop)
            known[g["match_id"]] = ("jg", g)
    for g in (prev or {}).get("other_games", []):
        if g.get("match_id") and "learnings" in g and "highlights" in g and (g["learnings"] is None or g["learnings"].get("v", 0) >= 3):   # redo once for the learning loop
            known[g["match_id"]] = ("other", g)
    games, others = [], []
    new_ids = [m for m in ids if m not in known]
    done = 0
    for mid in ids:
        if mid in known:  # already analysed earlier – nothing to download
            kind, g = known[mid]
            (games if kind == "jg" else others).append(g)
            continue
        if progress:
            progress(done, len(new_ids))
        done += 1
        m = api.get(f"/lol/match/v5/matches/{mid}")
        info = m["info"]
        if info.get("gameDuration", 0) < 5 * 60 or info.get("queueId", 0) not in SR_QUEUES:
            skipped.add(mid)
            continue  # remake or not Summoner's Rift
        me = next(p for p in info["participants"] if p["puuid"] == puuid)
        role = me.get("teamPosition") or ""
        start = info.get("gameStartTimestamp", info.get("gameCreation", 0)) / 1000
        stats = metrics_of(me, info.get("gameDuration", 0))
        if role != "JUNGLE":
            opp = next((o for o in info["participants"] if o["teamId"] != me["teamId"] and o.get("teamPosition") == role), None)
            tl_o = None
            try:   # per-game coaching (top 3 good / bad + learnings) for every role, timeline when available
                from .learnings import game_learnings
                try:
                    tl_o = api.get(f"/lol/match/v5/matches/{mid}/timeline")
                except Exception:
                    tl_o = None
                learn = game_learnings(m, tl_o, puuid)
            except Exception:
                learn = None
            stats.update(_tl_stats(m, tl_o, me))
            others.append({"match_id": mid, "champion": me["championName"], "role": role, "win": me["win"],
                           "kda": f"{me['kills']}/{me['deaths']}/{me['assists']}", "game_start": start,
                           "duration": info.get("gameDuration", 0), "stats": stats,
                           "enemy": opp["championName"] if opp else "?", "learnings": learn,
                           "deaths": _deaths(m, tl_o, puuid), "board": _board(m, puuid), "highlights": _hl(m, tl_o, puuid),
                           "queue": info.get("queueId", 0)})
            continue
        tl = api.get(f"/lol/match/v5/matches/{mid}/timeline")
        r = review_match(m, tl, puuid)
        if r:
            r["deep"] = deep_analyze(m, tl, puuid)
            r["game_start"] = r["deep"]["game_start"]
            r["duration"] = info.get("gameDuration", 0)
            r["stats"] = {**stats, **_tl_stats(m, tl, me)}
            r["role"] = "JUNGLE"
            r["deaths"] = _deaths(m, tl, puuid)
            r["board"] = _board(m, puuid)
            r["highlights"] = _hl(m, tl, puuid)
            r["queue"] = info.get("queueId", 0)
            games.append(r)
    newest = lambda g: -(g.get("game_start") or (g.get("deep") or {}).get("game_start") or 0)
    games.sort(key=newest)   # latest game on top
    others.sort(key=newest)
    try:   # learning loop: each game checks the targets of the previous game of the same role
        from .learnings import follow_up
        entries = [{"start": g.get("game_start"), "role": "JUNGLE", "learnings": (g.get("deep") or {}).get("learnings")} for g in games]
        entries += [{"start": g.get("game_start"), "role": g.get("role"), "learnings": g.get("learnings")} for g in others]
        follow_up(entries)
    except Exception:
        pass
    return {"games": games, "other_games": others, "summary": summarize([g for g in games if is_ranked(g)]), "skipped": sorted(skipped)[-200:],
            "ids": ids}


def summarize(games):
    if not games:
        return {"tips": ["Keine Jungle-Games in den letzten Spielen gefunden."]}
    n = len(games)
    wins = sum(g["win"] for g in games)
    top = sum(g["early_side"] == "Top-Seite" for g in games)
    gd10 = [g["gold_diff_10"] for g in games if g["gold_diff_10"] is not None]
    avg_gd10 = round(sum(gd10) / len(gd10)) if gd10 else 0
    cs5 = [g["jungle_cs_5"] for g in games if g["jungle_cs_5"] is not None]
    avg_cs5 = round(sum(cs5) / len(cs5), 1) if cs5 else 0
    lanes = {}
    for g in games:
        for k in g["ganks_pre14"]:
            lanes[k["lane"]] = lanes.get(k["lane"], 0) + 1
    no_early = sum(1 for g in games if not g["ganks_pre14"])
    early_deaths = sum(g["early_deaths"] for g in games)
    obj_ours = sum(g["objectives_pre20"]["ours"] for g in games)
    obj_theirs = sum(g["objectives_pre20"]["theirs"] for g in games)

    ej_areas = {}
    for g in games:
        a = g.get("enemy_jg_early_area")
        if a and a != "?":
            ej_areas[a] = ej_areas.get(a, 0) + 1
    tips = []
    if ej_areas:
        a, c = max(ej_areas.items(), key=lambda kv: kv[1])
        if c / n >= 0.5:
            tips.append(f"Gegner-Jungler war Min 2–4 in {c}/{n} Games im Bereich „{a}“ → dort früh warden.")
    share = round(100 * max(top, n - top) / n)
    if share >= 75:
        tips.append(f"{share}% deiner Early-Games auf der gleichen Seite → du bist vorhersehbar, Start variieren.")
    if avg_gd10 < -300:
        tips.append(f"Ø {avg_gd10} Gold @10 gegen den Gegner-Jungler → Clear/Tempo ist dein Hauptproblem.")
    if avg_cs5 and avg_cs5 < 20:
        tips.append(f"Ø {avg_cs5} Jungle-CS @5 → Full Clear zu langsam oder zu früh abgebrochen.")
    if no_early / n >= 0.4:
        tips.append(f"In {no_early}/{n} Games keine Kill-Beteiligung vor Min 14 → mehr Ganks/Counter-Ganks.")
    if early_deaths / n >= 0.7:
        tips.append("Viele Tode vor Min 10 → Invades/Facechecks reduzieren.")
    if obj_theirs > obj_ours:
        tips.append(f"Objectives vor Min 20: {obj_ours} vs {obj_theirs} → Drachen/Grubs früher setup-en.")
    if not tips:
        tips.append("Solide Werte – nächster Hebel: Objective-Setups und Tracking des Gegner-Junglers.")
    return {"games": n, "winrate": round(100 * wins / n), "top_side_share": round(100 * top / n),
            "avg_gold_diff_10": avg_gd10, "avg_jungle_cs_5": avg_cs5, "ganks_by_lane": lanes, "enemy_jg_early_areas": ej_areas,
            "objectives_pre20": f"{obj_ours}:{obj_theirs}", "tips": tips}
