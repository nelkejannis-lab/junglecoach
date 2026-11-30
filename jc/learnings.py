"""Per-game coaching: the 3 things that went best, the 3 that went worst (each with the reason in numbers) and
the learnings for the next game (concrete action + measurable target).

Works for every role on Summoner's Rift. Inputs are the Riot match (match-v5) and – optional – its timeline;
without a timeline the lane/death/throw signals are skipped. Every item is compared with the fixed role
reference from gamescore.REF ("good player of the role"), so a support is never told to farm and an ADC is
never judged on crowd control. Items are ranked by how far they are from that reference; small deviations
(inside a dead band) are not reported at all, so "3 good / 3 bad" can also be fewer when a game was average.
Wording stays factual: numbers and timestamps, no guessed intentions.
"""
from .gamescore import REF, SR_QUEUES

LANE_ROLES = ("TOP", "MIDDLE", "BOTTOM")
CS10_TARGET = {"TOP": 70, "MIDDLE": 75, "BOTTOM": 75, "JUNGLE": 55}     # CS at 10 min of a good player
ROLE_DE = {"TOP": "Top", "JUNGLE": "Jungler", "MIDDLE": "Mid", "BOTTOM": "ADC", "UTILITY": "Support", "NONE": "Spieler"}
OBJ_DE = {"DRAGON": "Drache", "BARON_NASHOR": "Baron", "RIFTHERALD": "Herald", "HORDE": "Grubs", "ATAKHAN": "Atakhan", "ELDER_DRAGON": "Elder"}


def _mmss(sec):
    return f"{int(sec // 60)}:{int(sec % 60):02d}"


def _timeline_facts(timeline, me, opp, parts):
    """Lane diffs, team gold swing and deaths from the timeline (None-safe)."""
    out = {}
    if not timeline:
        return out
    frames = (timeline.get("info") or {}).get("frames") or []
    if len(frames) < 2:
        return out
    pid, team = me["participantId"], me["teamId"]
    mates = [p["participantId"] for p in parts if p["teamId"] == team]
    foes = [p["participantId"] for p in parts if p["teamId"] != team]

    def pf(m, who):
        return frames[min(m, len(frames) - 1)]["participantFrames"].get(str(who), {})

    def cs(m, who):
        f = pf(m, who)
        return f.get("minionsKilled", 0) + f.get("jungleMinionsKilled", 0)

    if len(frames) > 10:
        out["cs10"] = cs(10, pid)
        if opp:
            out["gd10"] = pf(10, pid).get("totalGold", 0) - pf(10, opp["participantId"]).get("totalGold", 0)
            out["csd10"] = out["cs10"] - cs(10, opp["participantId"])
    if len(frames) > 15 and opp:
        out["gd15"] = pf(15, pid).get("totalGold", 0) - pf(15, opp["participantId"]).get("totalGold", 0)
    # team gold difference per minute -> biggest lead / deficit (throw / comeback)
    diff = [sum(pf(m, p).get("totalGold", 0) for p in mates) - sum(pf(m, p).get("totalGold", 0) for p in foes) for m in range(len(frames))]
    out["max_lead"], out["max_lead_min"] = max((v, m) for m, v in enumerate(diff))
    out["max_def"], out["max_def_min"] = min((v, m) for m, v in enumerate(diff))
    out["final_diff"] = diff[-1]
    events = [ev for fr in frames for ev in fr.get("events", [])]
    deaths, enemy_objs = [], [ev for ev in events if ev.get("type") == "ELITE_MONSTER_KILL" and ev.get("killerTeamId") != team]
    for ev in events:
        if ev.get("type") != "CHAMPION_KILL" or ev.get("victimId") != pid:
            continue
        t = ev["timestamp"] / 1000
        lost = next((o for o in enemy_objs if 0 <= o["timestamp"] / 1000 - t <= 90), None)
        deaths.append({"t": t, "n": 1 + len(ev.get("assistingParticipantIds") or []),
                       "gold": (ev.get("bounty") or 0) + (ev.get("shutdownBounty") or 0),
                       "lost_obj": OBJ_DE.get((lost or {}).get("monsterType"), (lost or {}).get("monsterType")) if lost else None})
    out["deaths"] = deaths
    # throw detail: enemy epic objective in the 3 minutes after the lead peaked and started to fall
    if out["max_lead"] >= 3000:
        t0 = out["max_lead_min"] * 60
        swing = next((o for o in enemy_objs if t0 <= o["timestamp"] / 1000 <= t0 + 600 and o.get("monsterType") in ("BARON_NASHOR", "ELDER_DRAGON", "DRAGON")), None)
        if swing:
            out["throw_obj"] = (OBJ_DE.get(swing.get("monsterType"), swing.get("monsterType")), swing["timestamp"] / 1000)
    return out


def game_learnings(match, timeline, puuid):
    info = (match or {}).get("info") or {}
    parts = info.get("participants") or []
    me = next((p for p in parts if p.get("puuid") == puuid), None)
    if not me or info.get("gameMode") in ("ARAM", "CHERRY") or (info.get("queueId") not in SR_QUEUES and info.get("queueId") is not None):
        return None
    mins = max(1.0, info.get("gameDuration", 0) / 60)
    if mins < 10:
        return None
    role = me.get("teamPosition") if me.get("teamPosition") in REF else "NONE"
    R, ch = REF[role], me.get("challenges") or {}
    team = [p for p in parts if p["teamId"] == me["teamId"]]
    opp = next((p for p in parts if p["teamId"] != me["teamId"] and p.get("teamPosition") == me.get("teamPosition") and role != "NONE"), None)
    tk = max(1, sum(p.get("kills", 0) for p in team))
    k, d, a = me.get("kills", 0), me.get("deaths", 0), me.get("assists", 0)
    kp, d10 = (k + a) / tk, d / mins * 10
    dmg = me.get("totalDamageDealtToChampions", 0) / max(1, sum(p.get("totalDamageDealtToChampions", 0) for p in team))
    obj = me.get("damageDealtToObjectives", 0) / max(1, sum(p.get("damageDealtToObjectives", 0) for p in team))
    csm = (me.get("totalMinionsKilled", 0) + me.get("neutralMinionsKilled", 0)) / mins
    vpm = me.get("visionScore", 0) / mins
    cw = ch.get("controlWardsPlaced", me.get("detectorWardsPlaced", 0)) or 0
    T = _timeline_facts(timeline, me, opp, parts)
    who = ROLE_DE[role]
    good, bad = [], []

    def add(lst, strength, key, title, why, lesson):
        lst.append({"key": key, "s": round(strength, 3), "title": title, "why": why, "lesson": lesson})

    # --- farm (not for supports)
    if role != "UTILITY":
        r = csm / R["csm"]
        cs10 = T.get("cs10")
        at10 = f" · {cs10} CS bei 10 Min (Ziel ~{CS10_TARGET.get(role, 60)})" if cs10 is not None else ""
        if r >= 1.1:
            add(good, r - 1, "farm", "Starkes Farmen", f"{csm:.1f} CS/Min – ein guter {who} liegt bei ~{R['csm']}{at10}.",
                "Farm-Tempo beibehalten: nach jedem Fight sofort zurück auf Wellen/Camps.")
        elif r <= .85:
            target = round(R["csm"] * .95, 1)
            add(bad, 1 - r, "farm", "Zu wenig Farm", f"{csm:.1f} CS/Min statt ~{R['csm']}{at10}. Gold fehlt dir für Item-Spikes.",
                f"Nächstes Game: mindestens {target} CS/Min. Zwischen Fights immer die nächste Welle bzw. das nächste Camp nehmen, statt mittig zu warten.")
    # --- lane phase vs direct opponent (timeline)
    gd = T.get("gd15", T.get("gd10"))
    if gd is not None and opp:
        at = 15 if "gd15" in T else 10
        if gd >= 700:
            add(good, gd / 1500, "lane", f"Lane gegen {opp.get('championName')} gewonnen", f"{gd:+} Gold bei Min {at} gegen deinen direkten Gegner"
                + (f", {T['csd10']:+} CS bei 10" if T.get("csd10") is not None else "") + ".", "Vorsprung früher in Plates, Objectives oder Ganks auf anderen Lanes umsetzen.")
        elif gd <= -700:
            add(bad, -gd / 1500, "lane", f"Lane gegen {opp.get('championName')} verloren", f"{gd:+} Gold bei Min {at} gegen deinen direkten Gegner"
                + (f", {T['csd10']:+} CS bei 10" if T.get("csd10") is not None else "") + ".",
                f"Nächstes Game: bei Min {at} höchstens −300 Gold. Gegen {opp.get('championName')} sicherer farmen und nur traden, wenn seine Hauptfähigkeit auf Cooldown ist.")
    # --- deaths
    deaths = T.get("deaths") or []
    early = [x for x in deaths if x["t"] < 600]
    r = R["d10"] / max(.4, d10)
    if d <= 2 and mins >= 20:
        add(good, .5 + (2 - d) * .15, "surv", "Kaum gestorben", f"Nur {d} Tod{'e' if d != 1 else ''} in {round(mins)} Min – dem Gegner kaum Gold geschenkt.",
            "So weiterspielen: Risiko nur eingehen, wenn du Sicht oder Zahlenvorteil hast.")
    elif r <= .75:
        worst = max(deaths, key=lambda x: (x["gold"], x["n"]), default=None)
        detail = ""
        if worst:
            detail = f" Teuerster Tod bei {_mmss(worst['t'])}" + (f" gegen {worst['n']} Gegner" if worst["n"] >= 2 else "") + \
                     (f", danach {worst['lost_obj']} für den Gegner" if worst["lost_obj"] else "") + "."
        add(bad, 1 - r + (.15 if worst and worst["lost_obj"] else 0), "surv", "Zu oft gestorben",
            f"{d} Tode ({d10:.1f} pro 10 Min, gut wären ≤{R['d10']}).{detail}",
            f"Nächstes Game: höchstens {max(3, round(R['d10'] * mins / 10))} Tode. Vor jedem Vorstoß kurz prüfen: Wo sind die Gegner, die du nicht siehst?")
    if len(early) >= 2 and role != "JUNGLE":
        add(bad, .35 + .1 * len(early), "early", "Früh in der Lane gestorben", f"{len(early)} Tode vor Minute 10 – das kostet Lane-Druck und Farm.",
            "Nächstes Game: 0 Tode vor Min 10. Bei fehlendem Gegner-Jungler auf der Map Welle nicht über die Mitte schieben.")
    # --- fights: kill participation + damage
    r = kp / R["kp"]
    if r >= 1.2:
        add(good, r - 1, "kp", "Bei fast jedem Kill dabei", f"{round(kp * 100)}% Kill-Beteiligung – Ziel für {who}: ~{round(R['kp'] * 100)}%.",
            "Weiter so: bei Objective-Fights rechtzeitig da sein.")
    elif r <= .75:
        add(bad, 1 - r, "kp", "Zu selten bei Kämpfen", f"{round(kp * 100)}% Kill-Beteiligung statt ~{round(R['kp'] * 100)}%.",
            f"Nächstes Game: ≥{round(R['kp'] * 100)}% Kill-Beteiligung. 60 s vor Drache/Herald mit dem Team gruppieren statt allein zu farmen.")
    if role not in ("UTILITY", "JUNGLE"):
        r = dmg / R["dmg"]
        if r >= 1.2:
            add(good, r - 1, "dmg", "Viel Schaden gemacht", f"{round(dmg * 100)}% des Team-Schadens (gut: ~{round(R['dmg'] * 100)}%).",
                "Gleiche Position in Fights halten: aus sicherer Distanz dauerhaft Schaden machen.")
        elif r <= .7:
            add(bad, 1 - r, "dmg", "Wenig Schaden in Fights", f"Nur {round(dmg * 100)}% des Team-Schadens (gut: ~{round(R['dmg'] * 100)}%).",
                "Nächstes Game: in Teamfights früher und länger Schaden machen – Ziel: das nächste erreichbare Ziel, nicht der Tank vorne zuerst.")
    sk = ch.get("soloKills", 0) or 0
    if sk >= 2 and role != "UTILITY":
        add(good, .3 + .1 * sk, "solo", f"{sk} Solo-Kills", f"Du hast {sk}× einen Gegner allein besiegt.", "Gleiche Trades wieder suchen, wenn dein Gegner wichtige Fähigkeiten verbraucht hat.")
    # --- vision
    r = vpm / R["vpm"]
    if r >= 1.25:
        add(good, (r - 1) * (1.3 if role in ("UTILITY", "JUNGLE") else 1), "vis", "Sehr gute Sicht", f"{vpm:.2f} Vision/Min (gut für {who}: ~{R['vpm']}), {cw} Control Wards.",
            "Beibehalten: vor jedem Objective den Fluss und den Eingang zur Grube warden.")
    elif r <= .7:
        add(bad, (1 - r) * (1.3 if role in ("UTILITY", "JUNGLE") else .8), "vis", "Zu wenig Sicht", f"{vpm:.2f} Vision/Min statt ~{R['vpm']}, {cw} Control Wards.",
            f"Nächstes Game: pro Back eine Control Ward kaufen und mindestens {max(2, round(mins / 8))} platzieren.")
    elif cw == 0 and mins >= 20:
        add(bad, .3, "cw", "Keine Control Ward", f"In {round(mins)} Minuten keine einzige Control Ward gesetzt.", "Nächstes Game: ab dem ersten Back immer eine Control Ward im Inventar.")
    # --- objectives (jungle and top carry most of it)
    r = obj / R["obj"]
    weight = 1.2 if role == "JUNGLE" else .9 if role == "TOP" else .6
    if r >= 1.3 and role != "UTILITY":
        add(good, (r - 1) * weight, "obj", "Starker Objective-Druck", f"{round(obj * 100)}% des Team-Schadens an Türmen und Monstern (gut: ~{round(R['obj'] * 100)}%).",
            "Weiter nach jedem gewonnenen Fight sofort einen Turm oder Monster nehmen.")
    elif r <= .6 and role in ("JUNGLE", "TOP"):
        add(bad, (1 - r) * weight, "obj", "Wenig Objective-Druck", f"Nur {round(obj * 100)}% des Team-Schadens an Türmen und Monstern (gut: ~{round(R['obj'] * 100)}%).",
            "Nächstes Game: nach jedem Kill oder gewonnenen Fight sofort Turm, Plates oder Monster – nicht zurück in den Jungle bzw. die Lane.")
    plates = ch.get("turretPlatesTaken", 0) or 0
    if plates >= 3 and role in LANE_ROLES:
        add(good, .25 + .08 * plates, "plates", f"{plates} Turm-Plates geholt", "Frühes Gold, das dein Gegner nicht bekommt.", "Gleiches Muster: bei Lane-Vorteil Welle reinschieben und Plates schlagen.")
    if (ch.get("epicMonsterSteals") or 0) >= 1:
        add(good, .6, "steal", "Objective gestohlen", f"{ch['epicMonsterSteals']}× ein episches Monster gestohlen.", "Smite/Burst-Timing klappt – bei Objectives weiter in Reichweite bleiben.")
    if role == "JUNGLE":
        inv = ch.get("enemyJungleMonsterKills", 0) or 0
        if inv >= 12:
            add(good, .3 + inv / 60, "invade", "Gegner-Jungle ausgeraubt", f"{inv} Monster im gegnerischen Jungle genommen.", "Weiter invaden, wenn deine Lanes Prio haben.")
    # --- game flow: throw / comeback (timeline)
    if T.get("max_lead", 0) >= 3000 and not me.get("win"):
        extra = f" Danach holte der Gegner {T['throw_obj'][0]} ({_mmss(T['throw_obj'][1])})." if T.get("throw_obj") else ""
        add(bad, .9 + T["max_lead"] / 10000, "throw", "Vorsprung verspielt", f"Dein Team führte bei Min {T['max_lead_min']} mit {T['max_lead']:,} Gold und verlor trotzdem.{extra}".replace(",", "."),
            "Nächstes Game mit Vorsprung: als Gruppe spielen, Baron/Drache nur mit Sicht starten und nach einem Fight-Sieg Türme nehmen statt weiter zu jagen.")
    elif T.get("max_def", 0) <= -3000 and me.get("win"):
        add(good, .7 + -T["max_def"] / 10000, "comeback", "Comeback geschafft", f"Bei Min {T['max_def_min']} lag dein Team {abs(T['max_def']):,} Gold hinten und hat trotzdem gewonnen.".replace(",", "."),
            "Ruhig bleiben, wenn es schlecht läuft: auf Fehler des Gegners warten und gemeinsam auf Objectives spielen.")

    good.sort(key=lambda x: -x["s"])
    bad.sort(key=lambda x: -x["s"])
    good, bad = good[:3], bad[:3]
    lessons = [{"text": b["lesson"], "from": b["key"], "kind": "fix"} for b in bad[:2]]
    if good:
        lessons.append({"text": good[0]["lesson"], "from": good[0]["key"], "kind": "keep"})
    for b in bad[2:]:
        if len(lessons) < 3:
            lessons.append({"text": b["lesson"], "from": b["key"], "kind": "fix"})
    return {"v": 1, "role": role, "good": good, "bad": bad, "lessons": lessons[:3], "timeline": bool(T)}
