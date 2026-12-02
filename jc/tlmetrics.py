"""Timeline-based KPIs that Riot's match summary does not have (shared by app + crawler – keep identical
in junglecoach-data/jc/tlmetrics.py):

* clear    – seconds until the first full clear (24 jungle CS), junglers only
* gd10     – gold difference vs. the lane opponent at 10:00
* ganks14  – kills/assists of a jungler on a lane (top/mid/bot zone) before 14:00
"""
MAP = 14870


def _lane(x, y):
    if x < 2200 or y > MAP - 2200:
        return "top"
    if y < 2200 or x > MAP - 2200:
        return "bot"
    if abs(x - y) < 1400:
        return "mid"
    return None


def per_player(match, timeline):
    """{participantId: {"clear", "gd10", "ganks14"}} (keys only where they make sense)."""
    info = match.get("info", {})
    P = info.get("participants", [])
    frames = (timeline or {}).get("info", {}).get("frames", [])
    if not frames:
        return {}
    out = {p["participantId"]: {} for p in P}
    # first clear: first moment with >= 24 jungle CS, interpolated between minute frames
    for p in P:
        if p.get("teamPosition") != "JUNGLE":
            continue
        pid, prev = str(p["participantId"]), (0, 0)
        for f in frames:
            j = (f.get("participantFrames", {}).get(pid) or {}).get("jungleMinionsKilled", 0)
            ts = f.get("timestamp", 0) / 1000
            if j >= 24 and ts <= 420:
                a = (24 - prev[1]) / max(1, j - prev[1])
                out[p["participantId"]]["clear"] = round(prev[0] + a * (ts - prev[0]))
                break
            prev = (ts, j)
    f10 = next((f for f in frames if f.get("timestamp", 0) >= 600000), None)
    if f10:
        gold = {p["participantId"]: (f10.get("participantFrames", {}).get(str(p["participantId"])) or {}).get("totalGold", 0) for p in P}
        for p in P:
            opp = next((o for o in P if o.get("teamId") != p.get("teamId") and o.get("teamPosition") == p.get("teamPosition")
                        and p.get("teamPosition")), None)
            if opp:
                out[p["participantId"]]["gd10"] = gold[p["participantId"]] - gold[opp["participantId"]]
    junglers = {p["participantId"] for p in P if p.get("teamPosition") == "JUNGLE"}
    for pid in junglers:
        out[pid]["ganks14"] = 0
    for f in frames:
        for e in f.get("events", []):
            if e.get("type") != "CHAMPION_KILL" or e.get("timestamp", 0) > 840000:
                continue
            pos = e.get("position") or {}
            if not _lane(pos.get("x", 7400), pos.get("y", 7400)):
                continue
            for pid in {e.get("killerId"), *(e.get("assistingParticipantIds") or [])} & junglers:
                out[pid]["ganks14"] += 1
    return out


def wp_samples(match, timeline):
    """Training rows for the win probability model: (features of team 100 at several minutes, team 100 won)."""
    from .winprob import features
    info = match.get("info", {})
    win = next((1 if t.get("win") else 0 for t in info.get("teams", []) if t.get("teamId") == 100), None)
    if win is None:
        return []
    end = info.get("gameDuration", 0)
    return [(features(match, timeline, 100, m * 60000), win) for m in (5, 8, 11, 14, 17, 20, 24, 28, 32, 36) if m * 60 < end - 30]
