"""Death analysis from Match-v5 + timeline: for every own death WHERE (zone), HOW MANY enemies hit you,
level/gold situation, and what it COST (objective/tower the enemy took right after).
Used for the clip cards (the clip of a death gets this context) and the per-game coaching.
Pure functions – no API calls."""

MAP = 14870

POS_DE = {"TOP": "Top", "JUNGLE": "Jungle", "MIDDLE": "Mid", "BOTTOM": "Bot", "UTILITY": "Support"}
OBJ = {"DRAGON": ("Drache", "Dragon"), "BARON_NASHOR": ("Baron", "Baron"), "RIFTHERALD": ("Herald", "Herald"),
       "HORDE": ("Voidgrubs", "Voidgrubs"), "ATAKHAN": ("Atakhan", "Atakhan"), "ELDER_DRAGON": ("Elder", "Elder")}


def zone(x, y, team_id):
    """Rough Summoner's Rift zone of a point, from the view of team_id (100 = blue, bottom-left)."""
    own_half = (x + y < MAP) == (team_id == 100)
    if x + y < 3600 or x + y > 2 * MAP - 3600:
        base_own = (x + y < 3600) == (team_id == 100)
        return ("base_own" if base_own else "base_enemy")
    if x < 2200 or y > MAP - 2200:
        return "top"
    if y < 2200 or x > MAP - 2200:
        return "bot"
    if abs(x - y) < 1400:
        return "mid"
    if abs((x + y) - MAP) < 1500:
        return "river"
    return "jungle_own" if own_half else "jungle_enemy"


ZONE_TXT = {"base_own": ("in deiner Base", "in your base"), "base_enemy": ("in der Gegner-Base", "in the enemy base"),
            "top": ("auf Top", "top lane"), "bot": ("auf Bot", "bot lane"), "mid": ("auf Mid", "mid lane"),
            "river": ("im Fluss", "in the river"), "jungle_own": ("in deinem Jungle", "in your jungle"),
            "jungle_enemy": ("im Gegner-Jungle", "in the enemy jungle"),
            "unknown": ("Ort folgt mit Riots Daten", "location follows with Riot's data")}


def _frame_at(timeline, ms):
    frames = (timeline or {}).get("info", {}).get("frames", [])
    best = None
    for f in frames:
        if f.get("timestamp", 0) <= ms:
            best = f
    return best or (frames[0] if frames else None)


def death_context(match, timeline, puuid):
    """List of own deaths with context, oldest first. Each:
    {t, zone, zone_de/en, enemies, killer, lvl_diff, cost: [..], cost_en, severity, lesson, lesson_en}"""
    info = match.get("info", {})
    parts = info.get("participants", [])
    me = next((p for p in parts if p.get("puuid") == puuid), None)
    if not me or not timeline:
        return []
    pid, team = me.get("participantId"), me.get("teamId")
    by_pid = {p.get("participantId"): p for p in parts}
    events = [e for f in timeline.get("info", {}).get("frames", []) for e in f.get("events", [])]
    out = []
    for e in events:
        if e.get("type") != "CHAMPION_KILL" or e.get("victimId") != pid:
            continue
        ts = e.get("timestamp", 0)
        pos = e.get("position")
        z = zone(pos.get("x", 7400), pos.get("y", 7400), team) if pos else "unknown"   # instant report: no positions yet
        dmg_from = {d.get("participantId") for d in (e.get("victimDamageReceived") or [])
                    if d.get("participantId") and by_pid.get(d.get("participantId"), {}).get("teamId") != team}
        enemies = max(len(dmg_from), 1 + len(e.get("assistingParticipantIds") or []))
        killer = by_pid.get(e.get("killerId"), {})
        fr = _frame_at(timeline, ts) or {}
        pf = fr.get("participantFrames", {})
        my_lvl = (pf.get(str(pid)) or {}).get("level")
        k_lvl = (pf.get(str(e.get("killerId"))) or {}).get("level")
        lvl_diff = (my_lvl - k_lvl) if (my_lvl and k_lvl) else None
        # what did the enemy take in the next 90 s (that is what the death cost)
        cost, cost_en = [], []
        for x in events:
            if not (ts < x.get("timestamp", 0) <= ts + 90_000):
                continue
            if x.get("type") == "ELITE_MONSTER_KILL" and x.get("killerTeamId") and x.get("killerTeamId") != team:
                name = OBJ.get(x.get("monsterType"), (x.get("monsterType", "").title(),) * 2)
                cost.append(name[0]); cost_en.append(name[1])
            elif x.get("type") == "BUILDING_KILL" and x.get("teamId") == team:
                cost.append("Turm" if x.get("buildingType") == "TOWER_BUILDING" else "Inhibitor")
                cost_en.append("Tower" if x.get("buildingType") == "TOWER_BUILDING" else "Inhibitor")
        minute = ts / 60000
        sev = 1
        if cost:
            sev += 1
        if z in ("jungle_enemy", "base_enemy") or (z == "river" and enemies >= 2):
            sev += 1
        if lvl_diff is not None and lvl_diff <= -2:
            sev += 1
        try:   # how much win probability your team lost from this death through the next 90 s
            from .winprob import swing
            wp = swing(match, timeline, team, ts)
        except Exception:  # noqa: BLE001
            wp = None
        if wp is not None:
            sev = max(sev, 3 if wp <= -8 else 2 if wp <= -3 else 1)
        sev = min(3, sev)
        lesson, lesson_en = _lesson(z, enemies, lvl_diff, cost, minute, me.get("teamPosition"))
        out.append({"t": round(ts / 1000), "zone": z, "zone_de": ZONE_TXT[z][0], "zone_en": ZONE_TXT[z][1],
                    "enemies": enemies, "killer": killer.get("championName"), "lvl_diff": lvl_diff,
                    "cost": sorted(set(cost)), "cost_en": sorted(set(cost_en)), "severity": sev, "wp": wp,
                    "lesson": lesson, "lesson_en": lesson_en})
    return out


def _lesson(z, enemies, lvl_diff, cost, minute, role):
    if z == "jungle_enemy" and enemies >= 2:
        return ("Im Gegner-Jungle nur mit Prio deiner Lanes und Sicht – sonst bist du allein gegen mehrere.",
                "Only enter the enemy jungle with lane priority and vision – otherwise you are alone vs several.")
    if enemies >= 3:
        return ("3+ Gegner: Du warst zu weit vorne. Vor dem Nachrücken die Minimap zählen – fehlen Gegner, zurück.",
                "3+ enemies: you were too far forward. Count the minimap before stepping up – missing enemies, back off.")
    if lvl_diff is not None and lvl_diff <= -2:
        return (f"{-lvl_diff} Level hinter dem Killer: Kein Duell suchen – erst farmen/Level holen, dann kämpfen.",
                f"{-lvl_diff} levels behind your killer: don't take the duel – farm/level first, then fight.")
    if cost:
        return ("Der Tod hat " + ", ".join(sorted(set(cost))) + " gekostet: Vor Objectives nicht riskant stehen – lebend ankommen.",
                "This death cost " + ", ".join(sorted(set(cost))) + ": don't take risks before objectives – arrive alive.")
    if z == "river" and minute < 15:
        return ("Fluss früh: Hier laufen beide Jungler – nur mit Ward oder Lane-Prio rein.",
                "Early river: both junglers path here – only go in with a ward or lane priority.")
    if z in ("top", "mid", "bot") and role != "JUNGLE":
        return ("Auf der Lane gestorben: Wo war der Gegner-Jungler zuletzt? Ohne Info Wave nicht überpushen.",
                "Died on lane: where was the enemy jungler last seen? Without info, don't overpush.")
    return ("Was wusstest du vor dem Tod über die Gegner? Ohne Info lieber sicher spielen.",
            "What did you know about the enemies before this death? Without info, play safe.")


def summary(deaths):
    """Short pattern over one game's deaths (for the coaching)."""
    if not deaths:
        return None
    zones = {}
    for d in deaths:
        zones[d["zone"]] = zones.get(d["zone"], 0) + 1
    top_zone, n = max(zones.items(), key=lambda kv: kv[1])
    costly = sum(1 for d in deaths if d["cost"])
    return {"n": len(deaths), "costly": costly, "zone": top_zone, "zone_n": n,
            "zone_de": ZONE_TXT[top_zone][0], "zone_en": ZONE_TXT[top_zone][1]}
