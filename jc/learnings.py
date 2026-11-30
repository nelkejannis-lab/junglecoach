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
ROLE_EN = {"TOP": "top laner", "JUNGLE": "jungler", "MIDDLE": "mid laner", "BOTTOM": "ADC", "UTILITY": "support", "NONE": "player"}
OBJ_EN = {"Drache": "Dragon", "Baron": "Baron", "Herald": "Herald", "Grubs": "Grubs", "Atakhan": "Atakhan", "Elder": "Elder"}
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
    who, who_en = ROLE_DE[role], ROLE_EN[role]
    good, bad = [], []

    def add(lst, strength, key, title, why, lesson):
        """title/why/lesson are (German, English) pairs."""
        lst.append({"key": key, "s": round(strength, 3), "title": title[0], "why": why[0], "lesson": lesson[0],
                    "title_en": title[1], "why_en": why[1], "lesson_en": lesson[1]})

    # --- farm (not for supports)
    if role != "UTILITY":
        r = csm / R["csm"]
        cs10 = T.get("cs10")
        tgt = CS10_TARGET.get(role, 60)
        at10 = (f" · {cs10} CS bei 10 Min (Ziel ~{tgt})", f" · {cs10} CS at 10 min (target ~{tgt})") if cs10 is not None else ("", "")
        if r >= 1.1:
            add(good, r - 1, "farm", ("Starkes Farmen", "Strong farming"),
                (f"{csm:.1f} CS/Min – ein guter {who} liegt bei ~{R['csm']}{at10[0]}.", f"{csm:.1f} CS/min – a good {who_en} sits at ~{R['csm']}{at10[1]}."),
                ("Farm-Tempo beibehalten: nach jedem Fight sofort zurück auf Wellen/Camps.", "Keep the farm pace: after every fight go straight back to waves/camps."))
        elif r <= .85:
            target = round(R["csm"] * .95, 1)
            add(bad, 1 - r, "farm", ("Zu wenig Farm", "Not enough farm"),
                (f"{csm:.1f} CS/Min statt ~{R['csm']}{at10[0]}. Gold fehlt dir für Item-Spikes.", f"{csm:.1f} CS/min instead of ~{R['csm']}{at10[1]}. You lack gold for item spikes."),
                (f"Nächstes Game: mindestens {target} CS/Min. Zwischen Fights immer die nächste Welle bzw. das nächste Camp nehmen, statt mittig zu warten.",
                 f"Next game: at least {target} CS/min. Between fights always take the next wave or camp instead of waiting mid."))
    # --- lane phase vs direct opponent (timeline)
    gd = T.get("gd15", T.get("gd10"))
    if gd is not None and opp:
        at, oc = (15 if "gd15" in T else 10), opp.get("championName")
        csd = (f", {T['csd10']:+} CS bei 10", f", {T['csd10']:+} CS at 10") if T.get("csd10") is not None else ("", "")
        if gd >= 700:
            add(good, gd / 1500, "lane", (f"Lane gegen {oc} gewonnen", f"Won lane vs {oc}"),
                (f"{gd:+} Gold bei Min {at} gegen deinen direkten Gegner{csd[0]}.", f"{gd:+} gold at min {at} vs your direct opponent{csd[1]}."),
                ("Vorsprung früher in Plates, Objectives oder Ganks auf anderen Lanes umsetzen.", "Turn the lead into plates, objectives or ganks on other lanes sooner."))
        elif gd <= -700:
            add(bad, -gd / 1500, "lane", (f"Lane gegen {oc} verloren", f"Lost lane vs {oc}"),
                (f"{gd:+} Gold bei Min {at} gegen deinen direkten Gegner{csd[0]}.", f"{gd:+} gold at min {at} vs your direct opponent{csd[1]}."),
                (f"Nächstes Game: bei Min {at} höchstens −300 Gold. Gegen {oc} sicherer farmen und nur traden, wenn seine Hauptfähigkeit auf Cooldown ist.",
                 f"Next game: at most −300 gold at min {at}. Farm safer against {oc} and only trade when their key ability is on cooldown."))
    # --- deaths
    deaths = T.get("deaths") or []
    early = [x for x in deaths if x["t"] < 600]
    r = R["d10"] / max(.4, d10)
    if d <= 2 and mins >= 20:
        add(good, .5 + (2 - d) * .15, "surv", ("Kaum gestorben", "Barely died"),
            (f"Nur {d} Tod{'e' if d != 1 else ''} in {round(mins)} Min – dem Gegner kaum Gold geschenkt.", f"Only {d} death{'s' if d != 1 else ''} in {round(mins)} min – hardly any gold given away."),
            ("So weiterspielen: Risiko nur eingehen, wenn du Sicht oder Zahlenvorteil hast.", "Keep playing like this: only take risks with vision or a numbers advantage."))
    elif r <= .75:
        worst = max(deaths, key=lambda x: (x["gold"], x["n"]), default=None)
        det = ("", "")
        if worst:
            det = (f" Teuerster Tod bei {_mmss(worst['t'])}" + (f" gegen {worst['n']} Gegner" if worst["n"] >= 2 else "") +
                   (f", danach {worst['lost_obj']} für den Gegner" if worst["lost_obj"] else "") + ".",
                   f" Costliest death at {_mmss(worst['t'])}" + (f" vs {worst['n']} enemies" if worst["n"] >= 2 else "") +
                   (f", then the enemy took {OBJ_EN.get(worst['lost_obj'], worst['lost_obj'])}" if worst["lost_obj"] else "") + ".")
        cap = max(3, round(R["d10"] * mins / 10))
        add(bad, 1 - r + (.15 if worst and worst["lost_obj"] else 0), "surv", ("Zu oft gestorben", "Died too often"),
            (f"{d} Tode ({d10:.1f} pro 10 Min, gut wären ≤{R['d10']}).{det[0]}", f"{d} deaths ({d10:.1f} per 10 min, good is ≤{R['d10']}).{det[1]}"),
            (f"Nächstes Game: höchstens {cap} Tode. Vor jedem Vorstoß kurz prüfen: Wo sind die Gegner, die du nicht siehst?",
             f"Next game: at most {cap} deaths. Before every push check: where are the enemies you can't see?"))
    if len(early) >= 2 and role != "JUNGLE":
        add(bad, .35 + .1 * len(early), "early", ("Früh in der Lane gestorben", "Died early in lane"),
            (f"{len(early)} Tode vor Minute 10 – das kostet Lane-Druck und Farm.", f"{len(early)} deaths before minute 10 – that costs lane pressure and farm."),
            ("Nächstes Game: 0 Tode vor Min 10. Bei fehlendem Gegner-Jungler auf der Map Welle nicht über die Mitte schieben.",
             "Next game: 0 deaths before min 10. If the enemy jungler is missing from the map, don't push the wave past the middle."))
    # --- fights: kill participation + damage
    r = kp / R["kp"]
    kpp, kpr = round(kp * 100), round(R["kp"] * 100)
    if r >= 1.2:
        add(good, r - 1, "kp", ("Bei fast jedem Kill dabei", "Part of almost every kill"),
            (f"{kpp}% Kill-Beteiligung – Ziel für {who}: ~{kpr}%.", f"{kpp}% kill participation – target for {who_en}: ~{kpr}%."),
            ("Weiter so: bei Objective-Fights rechtzeitig da sein.", "Keep it up: be on time for objective fights."))
    elif r <= .75:
        add(bad, 1 - r, "kp", ("Zu selten bei Kämpfen", "Too rarely in fights"),
            (f"{kpp}% Kill-Beteiligung statt ~{kpr}%.", f"{kpp}% kill participation instead of ~{kpr}%."),
            (f"Nächstes Game: ≥{kpr}% Kill-Beteiligung. 60 s vor Drache/Herald mit dem Team gruppieren statt allein zu farmen.",
             f"Next game: ≥{kpr}% kill participation. Group with your team 60 s before dragon/herald instead of farming alone."))
    if role not in ("UTILITY", "JUNGLE"):
        r = dmg / R["dmg"]
        dp, dr = round(dmg * 100), round(R["dmg"] * 100)
        if r >= 1.2:
            add(good, r - 1, "dmg", ("Viel Schaden gemacht", "High damage"),
                (f"{dp}% des Team-Schadens (gut: ~{dr}%).", f"{dp}% of team damage (good: ~{dr}%)."),
                ("Gleiche Position in Fights halten: aus sicherer Distanz dauerhaft Schaden machen.", "Hold the same position in fights: deal damage constantly from a safe distance."))
        elif r <= .7:
            add(bad, 1 - r, "dmg", ("Wenig Schaden in Fights", "Low damage in fights"),
                (f"Nur {dp}% des Team-Schadens (gut: ~{dr}%).", f"Only {dp}% of team damage (good: ~{dr}%)."),
                ("Nächstes Game: in Teamfights früher und länger Schaden machen – Ziel: das nächste erreichbare Ziel, nicht der Tank vorne zuerst.",
                 "Next game: deal damage earlier and longer in teamfights – hit the nearest reachable target, not the front-line tank first."))
    sk = ch.get("soloKills", 0) or 0
    if sk >= 2 and role != "UTILITY":
        add(good, .3 + .1 * sk, "solo", (f"{sk} Solo-Kills", f"{sk} solo kills"),
            (f"Du hast {sk}× einen Gegner allein besiegt.", f"You beat an opponent one-on-one {sk}×."),
            ("Gleiche Trades wieder suchen, wenn dein Gegner wichtige Fähigkeiten verbraucht hat.", "Look for the same trades when your opponent has used key abilities."))
    # --- vision
    r = vpm / R["vpm"]
    if r >= 1.25:
        add(good, (r - 1) * (1.3 if role in ("UTILITY", "JUNGLE") else 1), "vis", ("Sehr gute Sicht", "Great vision"),
            (f"{vpm:.2f} Vision/Min (gut für {who}: ~{R['vpm']}), {cw} Control Wards.", f"{vpm:.2f} vision/min (good for {who_en}: ~{R['vpm']}), {cw} control wards."),
            ("Beibehalten: vor jedem Objective den Fluss und den Eingang zur Grube warden.", "Keep it up: ward the river and the pit entrance before every objective."))
    elif r <= .7:
        nw = max(2, round(mins / 8))
        add(bad, (1 - r) * (1.3 if role in ("UTILITY", "JUNGLE") else .8), "vis", ("Zu wenig Sicht", "Too little vision"),
            (f"{vpm:.2f} Vision/Min statt ~{R['vpm']}, {cw} Control Wards.", f"{vpm:.2f} vision/min instead of ~{R['vpm']}, {cw} control wards."),
            (f"Nächstes Game: pro Back eine Control Ward kaufen und mindestens {nw} platzieren.", f"Next game: buy a control ward every back and place at least {nw}."))
    elif cw == 0 and mins >= 20:
        add(bad, .3, "cw", ("Keine Control Ward", "No control ward"),
            (f"In {round(mins)} Minuten keine einzige Control Ward gesetzt.", f"Not a single control ward in {round(mins)} minutes."),
            ("Nächstes Game: ab dem ersten Back immer eine Control Ward im Inventar.", "Next game: always carry a control ward from your first back."))
    # --- objectives (jungle and top carry most of it)
    r = obj / R["obj"]
    weight = 1.2 if role == "JUNGLE" else .9 if role == "TOP" else .6
    op, orf = round(obj * 100), round(R["obj"] * 100)
    if r >= 1.3 and role != "UTILITY":
        add(good, (r - 1) * weight, "obj", ("Starker Objective-Druck", "Strong objective pressure"),
            (f"{op}% des Team-Schadens an Türmen und Monstern (gut: ~{orf}%).", f"{op}% of team damage to towers and monsters (good: ~{orf}%)."),
            ("Weiter nach jedem gewonnenen Fight sofort einen Turm oder Monster nehmen.", "Keep taking a tower or monster right after every won fight."))
    elif r <= .6 and role in ("JUNGLE", "TOP"):
        add(bad, (1 - r) * weight, "obj", ("Wenig Objective-Druck", "Little objective pressure"),
            (f"Nur {op}% des Team-Schadens an Türmen und Monstern (gut: ~{orf}%).", f"Only {op}% of team damage to towers and monsters (good: ~{orf}%)."),
            ("Nächstes Game: nach jedem Kill oder gewonnenen Fight sofort Turm, Plates oder Monster – nicht zurück in den Jungle bzw. die Lane.",
             "Next game: after every kill or won fight go straight for tower, plates or a monster – not back to the jungle or lane."))
    plates = ch.get("turretPlatesTaken", 0) or 0
    if plates >= 3 and role in LANE_ROLES:
        add(good, .25 + .08 * plates, "plates", (f"{plates} Turm-Plates geholt", f"{plates} turret plates taken"),
            ("Frühes Gold, das dein Gegner nicht bekommt.", "Early gold your opponent doesn't get."),
            ("Gleiches Muster: bei Lane-Vorteil Welle reinschieben und Plates schlagen.", "Same pattern: with lane advantage, shove the wave and hit plates."))
    if (ch.get("epicMonsterSteals") or 0) >= 1:
        add(good, .6, "steal", ("Objective gestohlen", "Objective stolen"),
            (f"{ch['epicMonsterSteals']}× ein episches Monster gestohlen.", f"Stole an epic monster {ch['epicMonsterSteals']}×."),
            ("Smite/Burst-Timing klappt – bei Objectives weiter in Reichweite bleiben.", "Smite/burst timing works – keep staying in range at objectives."))
    if role == "JUNGLE":
        inv = ch.get("enemyJungleMonsterKills", 0) or 0
        if inv >= 12:
            add(good, .3 + inv / 60, "invade", ("Gegner-Jungle ausgeraubt", "Robbed the enemy jungle"),
                (f"{inv} Monster im gegnerischen Jungle genommen.", f"Took {inv} monsters in the enemy jungle."),
                ("Weiter invaden, wenn deine Lanes Prio haben.", "Keep invading when your lanes have priority."))
    # --- game flow: throw / comeback (timeline)
    if T.get("max_lead", 0) >= 3000 and not me.get("win"):
        lead = f"{T['max_lead']:,}"
        extra = (f" Danach holte der Gegner {T['throw_obj'][0]} ({_mmss(T['throw_obj'][1])}).", f" Then the enemy took {OBJ_EN.get(T['throw_obj'][0], T['throw_obj'][0])} ({_mmss(T['throw_obj'][1])}).") if T.get("throw_obj") else ("", "")
        add(bad, .9 + T["max_lead"] / 10000, "throw", ("Vorsprung verspielt", "Threw the lead"),
            (f"Dein Team führte bei Min {T['max_lead_min']} mit {lead.replace(',', '.')} Gold und verlor trotzdem.{extra[0]}", f"Your team led by {lead} gold at min {T['max_lead_min']} and still lost.{extra[1]}"),
            ("Nächstes Game mit Vorsprung: als Gruppe spielen, Baron/Drache nur mit Sicht starten und nach einem Fight-Sieg Türme nehmen statt weiter zu jagen.",
             "Next game with a lead: play as a group, start Baron/dragon only with vision and take towers after a won fight instead of chasing."))
    elif T.get("max_def", 0) <= -3000 and me.get("win"):
        dfc = f"{abs(T['max_def']):,}"
        add(good, .7 + -T["max_def"] / 10000, "comeback", ("Comeback geschafft", "Comeback win"),
            (f"Bei Min {T['max_def_min']} lag dein Team {dfc.replace(',', '.')} Gold hinten und hat trotzdem gewonnen.", f"Your team was {dfc} gold behind at min {T['max_def_min']} and still won."),
            ("Ruhig bleiben, wenn es schlecht läuft: auf Fehler des Gegners warten und gemeinsam auf Objectives spielen.", "Stay calm when it goes badly: wait for enemy mistakes and play for objectives together."))

    # ---- measurable targets: the next game of the same role checks them (learning loop, see follow_up)
    M = {"csm": round(csm, 2), "gd": gd if (gd is not None and opp) else None, "deaths": d,
         "early_deaths": len(early) if T else None, "kp": round(kp, 3), "dmg": round(dmg, 3), "solo": sk, "cw": cw,
         "vpm": round(vpm, 2), "obj": round(obj, 3), "plates": plates,
         "invade": (ch.get("enemyJungleMonsterKills", 0) or 0) if role == "JUNGLE" else None,
         "threw": (0 if me.get("win") else 1) if T.get("max_lead", 0) >= 3000 else None}
    cap, nw = max(3, round(R["d10"] * mins / 10)), max(2, round(mins / 8))
    checks = {("farm", "bad"): ("csm", ">=", round(R["csm"] * .95, 1)), ("farm", "good"): ("csm", ">=", R["csm"]),
              ("lane", "bad"): ("gd", ">=", -300), ("lane", "good"): ("gd", ">=", 0),
              ("surv", "bad"): ("deaths", "<=", cap), ("surv", "good"): ("deaths", "<=", 3),
              ("early", "bad"): ("early_deaths", "<=", 0), ("kp", "bad"): ("kp", ">=", R["kp"]), ("kp", "good"): ("kp", ">=", R["kp"]),
              ("dmg", "bad"): ("dmg", ">=", R["dmg"]), ("dmg", "good"): ("dmg", ">=", R["dmg"]), ("solo", "good"): ("solo", ">=", 1),
              ("vis", "bad"): ("cw", ">=", nw), ("vis", "good"): ("vpm", ">=", R["vpm"]), ("cw", "bad"): ("cw", ">=", 1),
              ("obj", "bad"): ("obj", ">=", R["obj"]), ("obj", "good"): ("obj", ">=", R["obj"]), ("plates", "good"): ("plates", ">=", 2),
              ("invade", "good"): ("invade", ">=", 8), ("throw", "bad"): ("threw", "<=", 0)}
    for kind, lst in (("good", good), ("bad", bad)):
        for x in lst:
            c = checks.get((x["key"], kind))
            x["check"] = {"m": c[0], "op": c[1], "v": c[2]} if c else None
    good.sort(key=lambda x: -x["s"])
    bad.sort(key=lambda x: -x["s"])
    good, bad = good[:3], bad[:3]
    lesson = lambda x, kind: {"text": x["lesson"], "text_en": x["lesson_en"], "from": x["key"], "kind": kind, "check": x.get("check")}
    lessons = [lesson(b, "fix") for b in bad[:2]]
    if good:
        lessons.append(lesson(good[0], "keep"))
    for b in bad[2:]:
        if len(lessons) < 3:
            lessons.append(lesson(b, "fix"))
    return {"v": 3, "role": role, "good": good, "bad": bad, "lessons": lessons[:3], "timeline": bool(T), "metrics": M}


# ---- learning loop: did the next game of the same role meet the targets of the game before?
METRIC_LBL = {"csm": ("CS/Min", "CS/min"), "gd": ("Gold vs. Gegner", "Gold vs opponent"), "deaths": ("Tode", "Deaths"),
              "early_deaths": ("Tode vor Min 10", "Deaths before min 10"), "kp": ("Kill-Beteiligung", "Kill participation"),
              "dmg": ("Schadensanteil", "Damage share"), "solo": ("Solo-Kills", "Solo kills"), "cw": ("Control Wards", "Control wards"),
              "vpm": ("Vision/Min", "Vision/min"), "obj": ("Objective-Schaden", "Objective damage"), "plates": ("Turm-Plates", "Turret plates"),
              "invade": ("Monster im Gegner-Jungle", "Enemy jungle monsters"), "threw": ("Vorsprung verspielt", "Lead thrown")}


def fmt_metric(m, v, en=False):
    if v is None:
        return "–"
    if m in ("kp", "dmg", "obj"):
        return f"{round(v * 100)}%"
    if m == "gd":
        return f"{int(v):+}"
    if m == "vpm":
        return f"{v:.2f}"
    if m == "csm":
        return f"{v:.1f}"
    if m == "threw":
        return ("yes" if v else "no") if en else ("ja" if v else "nein")
    return str(int(v)) if float(v).is_integer() else str(v)


def check_ok(check, metrics):
    """True / False, or None when the next game can't measure it (e.g. no timeline, no lead to throw)."""
    if not check or not metrics:
        return None
    a = metrics.get(check["m"])
    if a is None:
        return None
    return a >= check["v"] if check["op"] == ">=" else a <= check["v"]


def follow_up(entries):
    """entries: [{"start": epoch, "role": str, "learnings": dict}], any order. For every game that has an earlier
    game of the same role, adds learnings["followup"] = {"items": [...], "hit": n, "total": n} – the previous
    game's lessons checked against this game – plus a streak per lesson (games in a row the target was met)."""
    by_role = {}
    for e in sorted((e for e in entries if e.get("learnings")), key=lambda e: e.get("start") or 0):
        by_role.setdefault(e.get("role") or "NONE", []).append(e)
    for games in by_role.values():
        streak = {}   # (metric, op) -> games in a row met
        for prev, cur in zip(games, games[1:]):
            lp, lc = prev["learnings"], cur["learnings"]
            items = []
            for les in lp.get("lessons") or []:
                c = les.get("check")
                ok = check_ok(c, lc.get("metrics"))
                if c is None:
                    continue
                key = (c["m"], c["op"])
                streak[key] = streak.get(key, 0) + 1 if ok else 0
                lbl = METRIC_LBL.get(c["m"], (c["m"], c["m"]))
                items.append({"text": les.get("text"), "text_en": les.get("text_en"), "kind": les.get("kind"), "ok": ok,
                              "metric": lbl[0], "metric_en": lbl[1], "actual": fmt_metric(c["m"], (lc.get("metrics") or {}).get(c["m"])),
                              "actual_en": fmt_metric(c["m"], (lc.get("metrics") or {}).get(c["m"]), True),
                              "target": ("≥ " if c["op"] == ">=" else "≤ ") + fmt_metric(c["m"], c["v"]), "streak": streak[key] if ok else 0})
            done = [i for i in items if i["ok"] is not None]
            lc["followup"] = {"items": items, "hit": sum(1 for i in done if i["ok"]), "total": len(done),
                              "prev_start": prev.get("start")} if items else None
    return entries
