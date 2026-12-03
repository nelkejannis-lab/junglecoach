"""Tracked tasks ("Aufgaben") – the 3 most important things to improve, checked off automatically.

How it works (like an improvement plan):
* The coach's focus picks the 3 weakest measurable areas (vs. players on your champion in your elo).
* Each task has a concrete target per game, e.g. "CS @10 ≥ 62". After every RANKED game in your role
  Moosi checks it: ✓ or ✗ with your value.
* 3 hits within the last 5 games = done → XP, the task levels up (solid → good → strong) or the next
  weakest area takes its place. Bad games never delete progress, they just don't count.
Stored per account in DATA_DIR/quests/<account>.json. Normals never count (only ranked games are passed in).
"""
import hashlib
import json
import os
import threading
import time

from .paths import DATA_DIR

NEED, WINDOW, MAX_LEVEL = 3, 5, 3
LEVEL_NAME = {1: ("Solide", "Solid"), 2: ("Gut", "Good"), 3: ("Stark", "Strong")}
_LOCK = threading.RLock()

# what to actually DO in game for each metric (short, concrete – shown under the task)
TIPS = {
    "cs10": ("Jede Welle bis Min 10 sauber farmen – Recall nur nach einer gepushten Welle.",
             "Farm every wave until 10 min – only recall after shoving a wave."),
    "jcs10": ("Full Clear bis ~3:30, danach keine Camps liegen lassen, wenn kein Gank wirklich offen ist.",
              "Full clear by ~3:30, then don't leave camps up unless a gank is really on."),
    "clear": ("Feste Clear-Route üben (Custom Game): Ziel Full Clear unter 3:30.",
              "Practise one fixed clear route (custom game): full clear under 3:30."),
    "kp": ("Bei Drachen/Grubs und Kämpfen in deiner Nähe da sein – vorher die Welle oder das Camp erledigen.",
           "Be there for dragons/grubs and nearby fights – finish your wave or camp first."),
    "deaths": ("Vor jedem Schritt nach vorne: Wo ist der Gegner-Jungler? Ohne Info nicht facechecken.",
               "Before every step forward: where is the enemy jungler? No info – no facecheck."),
    "dead_share": ("Ab Min 20 keine Solo-Tode mehr – Seitenlanes nur mit Sicht pushen.",
                   "From 20 min no solo deaths – only push side lanes with vision."),
    "vpm": ("Trinket immer auf Cooldown halten und bei jedem Recall eine Control Ward kaufen.",
            "Keep your trinket on cooldown and buy a control ward every recall."),
    "cw": ("Bei jedem Recall 1 Control Ward kaufen und vor Objectives setzen.",
           "Buy 1 control ward every recall and place it before objectives."),
    "gpm": ("Zwischen Kämpfen immer farmen – keine Zeit ohne Ziel auf der Map laufen.",
            "Farm between fights – never walk the map without a goal."),
    "dpm": ("In Kämpfen bis zum Ende Schaden machen – erst rausgehen, wenn wirklich nötig.",
            "Keep dealing damage until the fight is over – only leave when you really must."),
    "dmg_share": ("Mehr Zeit in Kämpfen mit deinem Team, weniger allein unterwegs.",
                  "Spend more time fighting with your team, less time alone."),
    "drag": ("60 s vor jedem Drachen: Welle pushen, Ward setzen, beim Pit sein.",
             "60 s before every dragon: push the wave, ward, be at the pit."),
    "early_kills": ("Ein geplanter Gank vor Min 6 auf die Lane mit CC und Prio.",
                    "One planned gank before 6 min on the lane with CC and priority."),
    "scuttles": ("Scuttle nur mit Prio deiner Lanes – dann aber beide holen.",
                 "Only take scuttle with lane priority – then take both."),
    "ganks14": ("2 Ganks vor Min 14 auf Lanes, die überpushen und deinen CC bekommen.",
                "2 ganks before 14 min on overextended lanes your CC can reach."),
    "gd10": ("Bis Min 10 keine unnötigen Trades/Tode – Gold kommt von CS und Plates.",
             "No pointless trades/deaths before 10 min – gold comes from CS and plates."),
}


def _path(account, directory=None):
    root = directory or os.path.join(DATA_DIR, "quests")
    os.makedirs(root, exist_ok=True)
    return os.path.join(root, hashlib.sha256((account or "").lower().encode()).hexdigest()[:24] + ".json")


def _load(account, directory=None):
    try:
        with open(_path(account, directory), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"v": 1, "active": [], "done": [], "xp": 0}


def _save(account, data, directory=None):
    p = _path(account, directory)
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(p + ".tmp", p)


def _ok(v, target, higher):
    return v >= target if higher else v <= target


def _new_quest(f, level, now, fmt):
    lv = (f.get("levels") or [f.get("target_val")] * 3)
    target = lv[min(level, len(lv)) - 1] if lv and lv[0] is not None else f.get("target_val")
    if target is None:
        return None
    m = f["metric"]
    tip = TIPS.get(m, (f.get("drill") or "", f.get("drill") or ""))
    sign = "≥" if f.get("higher", True) else "≤"
    return {"id": hashlib.sha256(f"{m}{level}{now}".encode()).hexdigest()[:12], "metric": m,
            "label": f.get("label") or f.get("title") or m, "title": f.get("title") or m, "level": level,
            "target": target, "target_txt": f"{sign} {fmt(m, target)}", "higher": bool(f.get("higher", True)),
            "why": f.get("why", ""), "tip": tip[0], "tip_en": tip[1], "role": f.get("role"),
            "started_at": now, "results": [], "status": "active"}


def update(account, plan, games, fmt, directory=None, now=None):
    """Re-checks the tasks against the (ranked, newest first) games and refills to 3. Returns a view dict."""
    with _LOCK:
        now = time.time() if now is None else now
        d = _load(account, directory)
        focus = [f for f in plan.get("focus") or [] if f.get("target_val") is not None and f.get("metric") != "tilt"]
        role = plan.get("main_role")
        just_done = []
        # 1) check every active task against the games played since it started
        for q in d["active"]:
            seen = {r["match_id"] for r in q["results"]}
            for g in sorted(games, key=lambda g: g.get("game_start") or 0):
                if (g.get("game_start") or 0) / (1000 if (g.get("game_start") or 0) > 1e11 else 1) < q["started_at"] - 60:
                    continue
                if q["metric"] not in (g.get("stats") or {}) or (q.get("role") and (g.get("role") or "JUNGLE") != q["role"]):
                    continue
                mid = g.get("match_id") or str(g.get("game_start"))
                if mid in seen:
                    continue
                v = g["stats"][q["metric"]]
                q["results"].append({"match_id": mid, "val": v, "val_txt": fmt(q["metric"], v), "ok": _ok(v, q["target"], q["higher"]),
                                     "champion": g.get("champion"), "win": g.get("win"), "at": g.get("game_start")})
                seen.add(mid)
            window = q["results"][-WINDOW:]
            q["hits"] = sum(1 for r in window if r["ok"])
            if q["hits"] >= NEED:
                q.update(status="done", done_at=now, xp=100 * q["level"])
                d["xp"] = d.get("xp", 0) + q["xp"]
                d["done"] = ([q] + d["done"])[:30]
                just_done.append(q)
        d["active"] = [q for q in d["active"] if q["status"] == "active"]
        # 2) a finished task levels up (same skill, higher bar) – otherwise the next weakest area comes in
        for q in just_done:
            f = next((x for x in focus if x["metric"] == q["metric"]), None) or \
                {"metric": q["metric"], "label": q["label"], "title": q["title"], "higher": q["higher"], "why": q["why"],
                 "role": q.get("role"), "levels": None, "target_val": None}
            if q["level"] < MAX_LEVEL and f.get("levels"):
                nq = _new_quest(f, q["level"] + 1, now, fmt)
                if nq and not any(a["metric"] == nq["metric"] for a in d["active"]):
                    d["active"].append(nq)
        # 3) fill up to 3 from the coach focus (weakest first); skip skills mastered in the last 14 days
        recent_max = {q["metric"] for q in d["done"] if q["level"] >= MAX_LEVEL and now - q.get("done_at", 0) < 14 * 86400}
        for f in focus:
            if len(d["active"]) >= 3:
                break
            if f["metric"] in recent_max or any(a["metric"] == f["metric"] for a in d["active"]):
                continue
            prev = max((q["level"] for q in d["done"] if q["metric"] == f["metric"]), default=0)
            # start where you are: if your median already beats level 1, start at level 2
            lv = 1
            levels = f.get("levels") or []
            med = f.get("med")
            while med is not None and lv < MAX_LEVEL and lv <= len(levels) and levels[lv - 1] is not None \
                    and _ok(med, levels[lv - 1], f.get("higher", True)):
                lv += 1
            nq = _new_quest(f, max(lv, min(MAX_LEVEL, prev + 1) if prev else lv), now, fmt)
            if nq:
                d["active"].append(nq)
        # drop tasks for another main role (you switched role)
        d["active"] = [q for q in d["active"] if not role or not q.get("role") or q["role"] == role][:3]
        _save(account, d, directory)
        level_xp = d.get("xp", 0)
        return {"active": [_view(q) for q in d["active"]], "done": [_view(q) for q in d["done"][:6]],
                "just_done": [_view(q) for q in just_done], "xp": level_xp, "rank": level_xp // 500 + 1,
                "rank_pct": round(100 * (level_xp % 500) / 500), "done_n": len(d["done"]), "need": NEED, "window": WINDOW}


def _view(q):
    window = q["results"][-WINDOW:]
    return {**{k: q[k] for k in ("id", "metric", "label", "title", "level", "target_txt", "why", "tip", "tip_en", "status")},
            "level_name": LEVEL_NAME[q["level"]], "hits": sum(1 for r in window if r["ok"]),
            "results": window, "games": len(q["results"]), "xp": q.get("xp", 100 * q["level"]), "done_at": q.get("done_at")}


def current(account, directory=None):
    """Active tasks without re-evaluating (for the in-game Tab window)."""
    with _LOCK:
        d = _load(account, directory)
    return [_view(q) | {"higher": q["higher"], "target": q["target"]} for q in d.get("active", [])]


def live_value(q, live, store):
    """This game's live value for a task, where the Live Client API has it. Returns (text, ok or None)."""
    from .coach import _fmt
    t = live.get("_t") or 0
    if t + 5 < store.get("last_t", 0):   # game clock went back = a new game
        store.clear()
    store["last_t"] = max(t, store.get("last_t", 0))
    m = q["metric"]
    try:
        k, dth, a = (int(x) for x in str(live.get("my_kda") or "0/0/0").split("/"))
    except ValueError:
        k = dth = a = 0
    if m in ("deaths",):
        v = dth
    elif m in ("cs10", "jcs10"):
        cs = live.get("my_cs") or 0
        if t < 600:   # on the way to 10 min: projection
            v = round(cs / max(t, 60) * 600) if t > 90 else None
        else:
            if "cs10" not in store:   # first look after 10:00 in this game
                store["cs10"] = cs
            v = store["cs10"]
    else:
        return None, None
    if v is None:
        return None, None
    ok = v >= q["target"] if q["higher"] else v <= q["target"]
    return _fmt(m, v), ok
