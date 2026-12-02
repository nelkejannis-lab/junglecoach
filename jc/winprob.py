"""Win probability (WP) from the Match-v5 timeline, in the style of Riot's broadcast stat:
how likely did YOUR team win at any moment, from gold lead (weighted by game time), towers, dragons,
grubs, herald, barons and inhibitors. Used to say how much a single death really cost
("-9 % Siegchance") – the biggest swings are the most important lessons of a game.

The default weights are a sensible prior; the crawler (junglecoach-data) fits the same features on
thousands of real ranked games and ships them as `wp_model` – then those are used.
Same features in both places: keep `features()` identical in junglecoach-data/jc/winprob.py.
"""
import math

DEFAULT = {"v": 0, "b0": 0.0, "gd": 0.45, "tower": 0.12, "dragon": 0.12, "grub": 0.03, "herald": 0.08,
           "baron": 0.35, "inhib": 0.40, "kill": 0.0}
MODEL = {"m": None}   # app sets the trained model (from the meta db) when available
FEATS = ("gd", "tower", "dragon", "grub", "herald", "baron", "inhib", "kill")
_OBJ = {"DRAGON": "dragon", "ELDER_DRAGON": "dragon", "HORDE": "grub", "RIFTHERALD": "herald", "BARON_NASHOR": "baron"}


def _gold_at(frames, team_pids, ms):
    """Team gold at ms, linearly between the minute frames."""
    prev = None
    for f in frames:
        ts = f.get("timestamp", 0)
        tot = sum((f.get("participantFrames", {}).get(str(p)) or {}).get("totalGold", 0) for p in team_pids)
        if ts >= ms:
            if prev is None or ts == prev[0]:
                return tot
            a = (ms - prev[0]) / (ts - prev[0])
            return prev[1] + a * (tot - prev[1])
        prev = (ts, tot)
    return prev[1] if prev else 0


def features(match, timeline, team, ms):
    """Feature vector for `team` (100/200) at time ms – differences (own minus enemy)."""
    info = match.get("info", {})
    P = info.get("participants", [])
    own = [p["participantId"] for p in P if p.get("teamId") == team]
    opp = [p["participantId"] for p in P if p.get("teamId") != team]
    frames = (timeline or {}).get("info", {}).get("frames", [])
    minute = max(1.0, ms / 60000)
    gd = (_gold_at(frames, own, ms) - _gold_at(frames, opp, ms)) / 1000
    x = {k: 0.0 for k in FEATS}
    x["gd"] = gd / (1 + minute / 20)   # 1k gold early is worth more than 1k gold at 35 min
    pid_team = {p["participantId"]: p.get("teamId") for p in P}
    for f in frames:
        for e in f.get("events", []):
            if e.get("timestamp", 0) > ms:
                continue
            ty = e.get("type")
            if ty == "ELITE_MONSTER_KILL" and e.get("monsterType") in _OBJ:
                k = _OBJ[e["monsterType"]]
                x[k] += 1 if e.get("killerTeamId") == team else -1
            elif ty == "BUILDING_KILL":   # teamId = the team that LOST the building
                k = "tower" if e.get("buildingType") == "TOWER_BUILDING" else "inhib"
                x[k] += -1 if e.get("teamId") == team else 1
            elif ty == "CHAMPION_KILL":
                x["kill"] += 1 if pid_team.get(e.get("killerId")) == team else -1
    return x


def prob(x, model=None):
    m = model or MODEL["m"] or DEFAULT
    z = m.get("b0", 0.0) + sum(m.get(k, 0.0) * x.get(k, 0.0) for k in FEATS)
    return 1 / (1 + math.exp(-max(-30, min(30, z))))


def at(match, timeline, team, ms, model=None):
    return prob(features(match, timeline, team, ms), model)


def swing(match, timeline, team, ms, after_s=90, model=None):
    """WP change for `team` from just before ms to after_s later (percentage points, rounded)."""
    end = (match.get("info", {}).get("gameDuration") or 10 ** 6) * 1000
    a = at(match, timeline, team, max(0, ms - 5000), model)
    b = at(match, timeline, team, min(end, ms + after_s * 1000), model)
    return round(100 * (b - a), 1)


def fit(samples, iters=400, lr=0.5, l2=1e-3):
    """Logistic regression on [(x_dict, win)] – plain Python (a few 10k samples are fine), used by the crawler."""
    w = {k: 0.0 for k in FEATS}
    b0 = 0.0
    n = len(samples)
    if n < 500:
        return None
    for _ in range(iters):
        g = {k: 0.0 for k in FEATS}
        gb = 0.0
        for x, y in samples:
            z = b0 + sum(w[k] * x[k] for k in FEATS)
            p = 1 / (1 + math.exp(-max(-30, min(30, z))))
            d = p - y
            gb += d
            for k in FEATS:
                if x[k]:
                    g[k] += d * x[k]
        b0 -= lr * gb / n
        for k in FEATS:
            w[k] -= lr * (g[k] / n + l2 * w[k])
    return {"v": 1, "n": n, "b0": round(b0, 4), **{k: round(w[k], 4) for k in FEATS}}
