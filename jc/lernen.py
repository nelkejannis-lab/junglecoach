"""The learning loop – so a game turns into a lesson that sticks:

1. 2-minute review: after a game Moosi picks the most expensive moment (biggest win-probability loss),
   shows its clip and asks ONE question. Your answer becomes your own if-then rule.
2. The rule travels into the next game (champ select briefing, Tab window, ping reminder) and is checked
   automatically: did that kind of death happen again?
3. Patterns: deaths are grouped into types (alone in the enemy jungle, before an objective, outnumbered …).
   The most frequent one is named – with numbers.
4. Proof: per type the rate per game over time (e.g. 1.8 → 0.6). Falling = learned. Flat = Moosi says so.
5. Spaced repetition: reviewed clips come back after 3 / 7 / 14 / 30 days as a quiz ("what was the mistake?").
6. Smart highlights: the moments with the biggest win-probability swing – good ones too – with labels.
7. Week summary: games, LP, the pattern trend, next week's focus.

Pure functions + a small JSON store per account (DATA_DIR/lernen/<hash>.json). Only ranked games are passed in.
"""
import hashlib
import json
import os
import threading
import time

from .paths import DATA_DIR

_LOCK = threading.RLock()
OBJ_NAMES = {"Drache", "Baron", "Herald", "Voidgrubs", "Elder", "Atakhan"}
INTERVALS = [3, 7, 14, 30]   # days between repetitions

# type: (label de, label en, question de, question en, [(option de, option en, rule de, rule en)])
TYPES = {
    "pre_obj": ("Tod vor einem Objective", "Death before an objective",
                "Das Objective ging danach an den Gegner. Was hätte den Tod verhindert?",
                "The objective went to the enemy afterwards. What would have prevented the death?",
                [("Früher am Pit sein und Sicht setzen", "Be at the pit earlier and ward",
                  "60 s vor jedem Objective: Welle pushen, Ward setzen, dann erst zum Pit.",
                  "60 s before every objective: push the wave, ward, then go to the pit."),
                 ("Nicht allein vorlaufen – auf mein Team warten", "Don't walk ahead alone – wait for my team",
                  "Vor Objectives nie als Erster in den Nebel – ich gehe mit meinem Team rein.",
                  "Before objectives I never walk into fog first – I go in with my team."),
                 ("Objective aufgeben, wenn wir in Unterzahl sind", "Give up the objective when we're outnumbered",
                  "Wenn wir am Objective in Unterzahl sind, tausche ich es gegen Camps oder Türme.",
                  "If we're outnumbered at an objective, I trade it for camps or towers.")]),
    "outnum": ("Gegen 3+ Gegner gestorben", "Died to 3+ enemies",
               "Drei oder mehr Gegner waren beteiligt. Was hast du übersehen?",
               "Three or more enemies were involved. What did you miss?",
               [("Wie viele Gegner auf der Map fehlen", "How many enemies were missing from the map",
                 "Bevor ich nach vorne gehe, zähle ich die Gegner auf der Map – fehlen 2+, gehe ich zurück.",
                 "Before stepping forward I count enemies on the map – if 2+ are missing, I back off."),
                ("Dass mein Team nicht nachkommt", "That my team wasn't following",
                 "Ich starte nur Kämpfe, wenn mindestens ein Teammate in der Nähe ist.",
                 "I only start fights when at least one teammate is close."),
                ("Dass ich zu wenig Leben/Cooldowns hatte", "That I had too little HP/cooldowns",
                 "Mit unter 50 % Leben oder ohne Flash gehe ich nicht in Kämpfe, sondern recalle.",
                 "Under 50 % HP or without Flash I don't fight – I recall.")]),
    "enemy_jg": ("Im Gegner-Jungle gestorben", "Died in the enemy jungle",
                 "Du bist im gegnerischen Jungle gestorben. Was hätte gefehlt?",
                 "You died in the enemy jungle. What was missing?",
                 [("Wissen, wo der Gegner-Jungler ist", "Knowing where the enemy jungler is",
                   "Ich gehe nur in den Gegner-Jungle, wenn ich den Gegner-Jungler zuletzt auf der anderen Seite gesehen habe.",
                   "I only enter the enemy jungle if I last saw their jungler on the other side."),
                  ("Prio meiner Lanes", "Priority from my lanes",
                   "Invade nur, wenn meine zwei nächsten Lanes gepusht haben und mitkommen können.",
                   "I only invade when my two nearest lanes have pushed and can follow."),
                  ("Ein Ward vor dem Reingehen", "A ward before going in",
                   "Kein Facecheck: erst Ward oder Sweeper, dann in den Gegner-Jungle.",
                   "No facecheck: ward or sweeper first, then into the enemy jungle.")]),
    "lvl_gap": ("Mit Level-Rückstand gekämpft", "Fought while behind in levels",
                "Du warst 2+ Level hinter deinem Killer. Was wäre besser gewesen?",
                "You were 2+ levels behind your killer. What would have been better?",
                [("Erst farmen und aufholen", "Farm and catch up first",
                  "Mit 2 Leveln Rückstand suche ich keine Kämpfe – erst Camps/Welle, dann Kampf.",
                  "Two levels behind I don't look for fights – camps/waves first, then fight."),
                 ("Diesem Gegner aus dem Weg gehen", "Avoid this enemy",
                  "Gegen den gefütterten Gegner spiele ich auf der anderen Map-Seite.",
                  "Against the fed enemy I play on the other side of the map."),
                 ("Nur mit Hilfe kämpfen", "Only fight with help",
                  "Gegen stärkere Gegner kämpfe ich nur 2-gegen-1.",
                  "Against stronger enemies I only fight 2-vs-1.")]),
    "river": ("Im Fluss erwischt", "Caught in the river",
              "Du wurdest im Fluss erwischt. Was hätte geholfen?",
              "You got caught in the river. What would have helped?",
              [("Sicht im Fluss", "Vision in the river",
                "Bevor ich in den Fluss gehe, liegt dort ein Ward – sonst laufe ich durch meinen Jungle.",
                "Before entering the river there's a ward – otherwise I walk through my jungle."),
               ("Lane-Prio vorher prüfen", "Check lane priority first",
                "Ich gehe nur zur Scuttle/in den Fluss, wenn meine Lanes Prio haben.",
                "I only go to scuttle/the river when my lanes have priority."),
               ("Den Kampf früher abbrechen", "Leave the fight earlier",
                "Wenn ein zweiter Gegner auftaucht, gehe ich sofort raus.",
                "When a second enemy shows up, I leave immediately.")]),
    "lane": ("Auf der Lane gestorben", "Died on a lane",
             "Du bist auf der Lane gestorben. Woran lag es am ehesten?",
             "You died on a lane. What was most likely the reason?",
             [("Zu weit vorne ohne Info", "Too far forward without info",
               "Ohne Info über den Gegner-Jungler pushe ich nicht über die Flussmitte.",
               "Without info on the enemy jungler I don't push past the river line."),
              ("Schlechter Trade", "Bad trade",
               "Ich trade nur, wenn die wichtigste Fähigkeit des Gegners auf Cooldown ist.",
               "I only trade when the enemy's key ability is on cooldown."),
              ("Zu spät recalled", "Recalled too late",
               "Unter 40 % Leben recalle ich nach der nächsten gepushten Welle.",
               "Under 40 % HP I recall after the next shoved wave.")]),
    "other": ("Sonstiger Tod", "Other death",
              "Was war hier der eigentliche Fehler?", "What was the actual mistake here?",
              [("Keine Info über die Gegner", "No info about the enemies",
                "Ohne Info über die Gegner spiele ich sicher und warte auf Sicht.",
                "Without info about the enemies I play safe and wait for vision."),
               ("Zu gierig", "Too greedy",
                "Wenn ich einen Kill nicht in 2 Sekunden sicher habe, lasse ich ihn.",
                "If I don't have a kill secured within 2 seconds, I let it go."),
               ("Falsche Position im Kampf", "Wrong position in the fight",
                "Im Kampf stehe ich hinter meinem Frontliner, nicht davor.",
                "In fights I stand behind my frontliner, not in front.")]),
}
OK_OPTION = ("War okay – bewusster Trade", "It was fine – a deliberate trade")


def classify(d):
    if set(d.get("cost") or []) & OBJ_NAMES:
        return "pre_obj"
    if (d.get("enemies") or 0) >= 3:
        return "outnum"
    if d.get("zone") in ("jungle_enemy", "base_enemy"):
        return "enemy_jg"
    if d.get("lvl_diff") is not None and d["lvl_diff"] <= -2:
        return "lvl_gap"
    if d.get("zone") == "river":
        return "river"
    if d.get("zone") in ("top", "mid", "bot"):
        return "lane"
    return "other"


def _key(account):
    return hashlib.sha256((account or "").lower().encode()).hexdigest()[:24]


def _path(account, directory=None):
    root = directory or os.path.join(DATA_DIR, "lernen")
    os.makedirs(root, exist_ok=True)
    return os.path.join(root, _key(account) + ".json")


def load(account, directory=None):
    try:
        with open(_path(account, directory), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"v": 1, "rules": [], "reviews": {}, "cards": []}


def save(account, data, directory=None):
    p = _path(account, directory)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(p + ".tmp", p)


# ---------------------------------------------------------------- 3 + 4: patterns with proof
def patterns(games, window=20):
    """games: ranked, newest first, each with "deaths". Rate per game per death type, first vs. recent half."""
    gs = [g for g in games if "deaths" in g][:window]
    if len(gs) < 4:
        return {"games": len(gs), "types": [], "top": None, "wp_series": []}
    chron = list(reversed(gs))
    per = []
    for g in chron:
        c = {}
        for d in g.get("deaths") or []:
            t = classify(d)
            c[t] = c.get(t, 0) + 1
        per.append(c)
    half = len(chron) // 2
    out = []
    for t, spec in TYPES.items():
        series = [c.get(t, 0) for c in per]
        total = sum(series)
        if total == 0:
            continue
        before = sum(series[:half]) / max(1, half)
        recent = sum(series[half:]) / max(1, len(series) - half)
        out.append({"type": t, "label": spec[0], "label_en": spec[1], "total": total, "rate": round(total / len(series), 2),
                    "before": round(before, 2), "recent": round(recent, 2), "series": series,
                    "trend": "down" if recent <= before * 0.7 and before > 0 else "up" if recent >= before * 1.3 and recent > 0.3 else "flat"})
    out.sort(key=lambda x: -x["rate"])
    wp = [round(sum(min(0, d.get("wp") or 0) for d in g.get("deaths") or []), 1) for g in chron]
    top = out[0] if out and out[0]["total"] >= 3 else None
    return {"games": len(gs), "types": out, "top": top, "wp_series": wp,
            "wp_before": round(sum(wp[:half]) / max(1, half), 1), "wp_recent": round(sum(wp[half:]) / max(1, len(wp) - half), 1)}


# ---------------------------------------------------------------- 1: the 2-minute review
def review_item(game):
    """The one moment of a game worth reviewing: the death that cost the most win probability."""
    ds = [d for d in game.get("deaths") or []]
    if not ds:
        return None
    d = min(ds, key=lambda x: (x.get("wp") if x.get("wp") is not None else -x.get("severity", 1) * 3))
    t = classify(d)
    spec = TYPES[t]
    clip = next((c for c in game.get("clips") or [] if c.get("type") == "death" and abs(c.get("t", 0) - d["t"]) <= 10), None)
    return {"match_id": game.get("match_id"), "t": d["t"], "type": t, "label": spec[0], "label_en": spec[1],
            "question": spec[2], "question_en": spec[3],
            "options": [{"text": o[0], "text_en": o[1]} for o in spec[4]] + [{"text": OK_OPTION[0], "text_en": OK_OPTION[1], "ok": True}],
            "context": d.get("zone_de"), "context_en": d.get("zone_en"), "enemies": d.get("enemies"), "wp": d.get("wp"),
            "killer": d.get("killer"), "lesson": d.get("lesson"), "lesson_en": d.get("lesson_en"),
            "clip": {"session_id": game.get("session_id"), "file": clip["file"]} if clip and game.get("session_id") else None,
            "champion": game.get("champion"), "win": game.get("win")}


def submit_review(data, item, option, now=None):
    """Stores the answer. A rule option becomes the active rule; with a clip a repetition card is scheduled."""
    now = time.time() if now is None else now
    spec = TYPES[item["type"]]
    data["reviews"][item["match_id"]] = {"at": now, "type": item["type"], "option": option, "t": item["t"]}
    rule = None
    if 0 <= option < len(spec[4]):
        o = spec[4][option]
        rule = {"id": hashlib.sha256(f"{item['match_id']}{now}".encode()).hexdigest()[:10], "type": item["type"],
                "text": o[2], "text_en": o[3], "created": now, "from_match": item["match_id"], "checks": []}
        data["rules"] = ([rule] + [r for r in data["rules"] if r.get("type") != item["type"]])[:6]
    if item.get("clip") and not any(c["match_id"] == item["match_id"] for c in data["cards"]):
        data["cards"].append({"id": hashlib.sha256(f"c{item['match_id']}{item['t']}".encode()).hexdigest()[:10],
                              "match_id": item["match_id"], "t": item["t"], "type": item["type"], "clip": item["clip"],
                              "champion": item.get("champion"), "due": now + INTERVALS[0] * 86400, "step": 0, "reps": 0})
    return rule


def pending_review(data, games, max_age_h=48, now=None):
    """The newest ranked game with a death that wasn't reviewed yet (only recent games)."""
    now = time.time() if now is None else now
    for g in games[:3]:
        if not g.get("match_id") or g["match_id"] in data["reviews"]:
            continue
        if now - (g.get("game_start") or 0) > max_age_h * 3600:
            return None
        it = review_item(g)
        if it:
            return it
    return None


# ---------------------------------------------------------------- 2: rule checked in the next games
def check_rules(data, games):
    """For the active rule: every ranked game after it was made – was there a death of that type? (✓ / ✗)"""
    rule = data["rules"][0] if data.get("rules") else None
    if not rule:
        return None
    seen = {c["match_id"] for c in rule["checks"]}
    for g in sorted(games, key=lambda g: g.get("game_start") or 0):
        if (g.get("game_start") or 0) <= rule["created"] - 60 or g.get("match_id") in seen or "deaths" not in g \
                or g.get("match_id") == rule.get("from_match"):
            continue
        n = sum(1 for d in g["deaths"] if classify(d) == rule["type"])
        rule["checks"].append({"match_id": g.get("match_id"), "ok": n == 0, "n": n, "champion": g.get("champion")})
    streak = 0
    for c in reversed(rule["checks"]):
        if not c["ok"]:
            break
        streak += 1
    rule["streak"] = streak
    rule["followed"] = sum(1 for c in rule["checks"] if c["ok"])
    rule["mastered"] = streak >= 5
    return rule


# ---------------------------------------------------------------- 5: spaced repetition
def due_card(data, now=None):
    now = time.time() if now is None else now
    due = sorted((c for c in data["cards"] if c["due"] <= now), key=lambda c: c["due"])
    if not due:
        return None
    c = due[0]
    others = [t for t in TYPES if t != c["type"] and t != "other"]
    k = int(hashlib.sha256(c["id"].encode()).hexdigest(), 16)
    opts = sorted([c["type"], others[k % len(others)], others[(k // 7) % len(others)] if others[(k // 7) % len(others)] != others[k % len(others)] else others[(k + 1) % len(others)]],
                  key=lambda t: hashlib.sha256((c["id"] + t).encode()).hexdigest())
    return {**c, "options": [{"type": t, "label": TYPES[t][0], "label_en": TYPES[t][1]} for t in opts],
            "n_due": len(due)}


def answer_card(data, card_id, chosen, now=None):
    now = time.time() if now is None else now
    c = next((x for x in data["cards"] if x["id"] == card_id), None)
    if not c:
        return None
    ok = chosen == c["type"]
    c["reps"] += 1
    if ok:
        c["step"] += 1
        if c["step"] >= len(INTERVALS):   # learned – card retires
            data["cards"] = [x for x in data["cards"] if x["id"] != card_id]
            return {"ok": True, "done": True, "type": c["type"]}
        c["due"] = now + INTERVALS[c["step"]] * 86400
    else:
        c["step"] = 0
        c["due"] = now + 86400
    return {"ok": ok, "done": False, "type": c["type"], "next_days": INTERVALS[c["step"]] if ok else 1}


# ---------------------------------------------------------------- 6: smart highlights
def highlights(match, timeline, puuid, top=5):
    """Biggest win-probability swings involving you – good AND bad – with labels (like a coach's VOD notes)."""
    try:
        from .winprob import swing
        from .deaths import zone
    except Exception:  # noqa: BLE001
        return []
    info = match.get("info", {})
    P = info.get("participants", [])
    me = next((p for p in P if p.get("puuid") == puuid), None)
    if not me or not timeline:
        return []
    pid, team, role = me.get("participantId"), me.get("teamId"), me.get("teamPosition")
    out = []
    for f in timeline.get("info", {}).get("frames", []):
        for e in f.get("events", []):
            ty, ts = e.get("type"), e.get("timestamp", 0)
            if ty == "CHAMPION_KILL" and (e.get("killerId") == pid or pid in (e.get("assistingParticipantIds") or [])):
                pos = e.get("position")
                z = zone(pos.get("x", 7400), pos.get("y", 7400), team) if pos else None
                if e.get("killerId") == pid and not e.get("assistingParticipantIds"):
                    lab = ("Solo-Kill", "Solo kill")
                elif role == "JUNGLE" and z in ("top", "mid", "bot") and ts < 900000:
                    lab = ("Gank", "Gank")
                else:
                    lab = ("Kill-Beteiligung", "Takedown")
                out.append({"t": round(ts / 1000), "good": True, "label": lab[0], "label_en": lab[1]})
            elif ty == "ELITE_MONSTER_KILL" and e.get("killerTeamId") == team and e.get("killerId") == pid:
                out.append({"t": round(ts / 1000), "good": True, "label": "Objective gesichert", "label_en": "Objective secured"})
            elif ty == "CHAMPION_KILL" and e.get("victimId") == pid:
                out.append({"t": round(ts / 1000), "good": False, "label": "Tod", "label_en": "Death"})
    for h in out:
        h["wp"] = swing(match, timeline, team, h["t"] * 1000, after_s=60)
        if abs(h["wp"]) >= 6:
            h["label"] += " · Gold-Swing" if h["good"] else " · großer Schwung"
            h["label_en"] += " · gold swing" if h["good"] else " · big swing"
    out.sort(key=lambda h: -abs(h["wp"]))
    return sorted(out[:top], key=lambda h: h["t"])


# ---------------------------------------------------------------- 7: week summary
def week(games, ranked_recent=None, now=None):
    now = time.time() if now is None else now
    lt = time.localtime(now)
    start = now - (lt.tm_wday * 86400 + lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec)
    this = [g for g in games if (g.get("game_start") or 0) >= start]
    last = [g for g in games if start - 7 * 86400 <= (g.get("game_start") or 0) < start]

    def deaths_of(gs, t):
        return round(sum(1 for g in gs for d in g.get("deaths") or [] if classify(d) == t) / max(1, len(gs)), 2)
    lp = sum(r.get("lp") or 0 for r in (ranked_recent or []) if (r.get("ts") or 0) >= start)
    p = patterns(games)
    focus = p["top"]["type"] if p.get("top") else None
    return {"games": len(this), "wins": sum(1 for g in this if g.get("win")), "lp": lp,
            "last_games": len(last), "last_wins": sum(1 for g in last if g.get("win")),
            "focus": focus, "focus_label": TYPES[focus][0] if focus else None, "focus_label_en": TYPES[focus][1] if focus else None,
            "focus_now": deaths_of(this, focus) if focus else None, "focus_last": deaths_of(last, focus) if focus else None}


def state(account, games, ranked_recent=None, directory=None, now=None):
    """Everything the Coach page needs for the learning loop; also persists rule checks."""
    with _LOCK:
        d = load(account, directory)
        rule = check_rules(d, games)
        save(account, d, directory)
        return {"patterns": patterns(games), "review": pending_review(d, games, now=now), "rule": rule,
                "card": due_card(d, now), "week": week(games, ranked_recent, now), "reviews_done": len(d["reviews"]),
                "cards_total": len(d["cards"])}


def active_rule(account, directory=None):
    d = load(account, directory)
    return d["rules"][0] if d.get("rules") else None
