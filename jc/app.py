"""Local dashboard server: http://localhost:8765 (second monitor / phone in same Wi-Fi)."""
import json
import os
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import urllib.error
import urllib.parse
import urllib.request

from .gamescore import is_ranked
from . import champselect, deep, friends, live, meta, meta_cloud, profile, ranked, recorder, review
from .ddragon import GameData
from .lcu import LCU

from .paths import DATA_DIR as ROOT, STATIC

STATE = {"phase": "Startet…", "champ_select": None, "live": None, "review": None, "error": None}
REC = {"obj": None}
TAPE = {"t": None}   # instant post-game report: the live game recorded from the Live Client API
META = {"stats": None, "crawler": None}
BUILD_CACHE = {}
GPM_BENCH = {}
OVERLAY = {"move": False, "pick": None}
LCU_REF = {"lcu": None}
AUTO_DONE = {}   # what was already pushed to the client in this champ select (item set / spells)


def auto_items_spells(cfg, gd, lcu, cs, done):
    """Optional automations in champ select: Moosi item set in the shop, Smite + Flash for junglers."""
    champ, cid = cs.get("my_champion"), None
    c = gd.champ(cs.get("my_champion_id")) or gd.champ(champ)
    if c:
        cid = c.get("key")
    b = cs.get("build") or {}
    if cfg.get("auto_item_set", True) and cid and b.get("core"):
        key = (champ, tuple(x.get("id") for x in b.get("core", [])), tuple(x.get("id") for x in b.get("situational", [])))
        if done.get("items") != key:
            blocks = [("Kern-Build in dieser Reihenfolge", [x["id"] for x in b["core"] if x.get("id")])]
            if b.get("boots") and b["boots"].get("id"):
                blocks.append(("Schuhe – " + (b["boots"].get("why") or "")[:40], [b["boots"]["id"]]))
            if b.get("situational"):
                blocks.append(("Situativ gegen dieses Team", [x["id"] for x in b["situational"] if x.get("id")]))
            try:
                res = lcu.set_item_set(cid, f"Moosi · {champ}", blocks)
                cs["items_msg"] = res.get("error") or "Item-Set im Shop ✓"
            except Exception as e:  # noqa: BLE001
                cs["items_msg"] = str(e)
            done["items"], done["items_msg"] = key, cs["items_msg"]
        else:
            cs["items_msg"] = done.get("items_msg")
    if cfg.get("auto_spells", False) and cs.get("assigned_role") == "JUNGLE" and not done.get("spells"):
        try:
            res = lcu.set_spells(11, 4)   # Smite + Flash, Flash stays on your side
            done["spells"] = True
            cs["spells_msg"] = res.get("error") or "Smite + Flash gesetzt ✓"
        except Exception as e:  # noqa: BLE001
            cs["spells_msg"] = str(e)   # the client connection of the poll loop (for manual actions like "set runes now")  # move mode requested from the app (settings button)
REVIEW_CACHE = os.path.join(ROOT, "review_cache.json")
EDITABLE = ["language", "role_auto", "main_role", "riot_id", "platform", "riot_api_key", "champion_pool", "auto_import_runes", "postgame_popup", "auto_item_set", "auto_spells", "runes_skip", "coach_all_accounts", "review_games", "profile_games",
            "meta_bracket", "meta_max_matches", "second_role", "rank_goal", "playstyle", "learn_focus", "onboarded"]


def riot_cred(cfg):
    """Own developer key if set, otherwise the logged-in session via the Jungle Coach server."""
    key = (cfg.get("riot_api_key") or "").strip()
    logged_in = bool(cfg.get("auth_token") and cfg.get("server_url"))
    # logged in: always through the Moosi server – it uses the admin's key (or the user's own key stored there),
    # so an old, expired key left in config.json can no longer break everything
    if logged_in:
        return f"jc:{cfg['auth_token']}@{cfg['server_url']}"
    if key.startswith("RGAPI-") and "xxxx" not in key:
        return key
    return None


NO_CRED = "Bitte zuerst in den Einstellungen anmelden (Discord oder Google)."


def save_config(cfg):
    with open(os.path.join(ROOT, "config.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def current_bracket(cfg):
    b = cfg.get("meta_bracket", "auto")
    if b == "auto":
        h = ranked.load_history(ranked.active_account(cfg.get("riot_id")))
        return meta.bracket_of(h[-1]["tier"]) if h else None
    return None if b in ("all", "", None) else b


COACH = {}
# questionnaire focus -> coach metrics that become the first tracked tasks (only reorders the coach's own focus)
FOCUS_METRICS = {"deaths": ("deaths", "dead_share"), "farm": ("cs10", "jcs10", "gpm", "clear"), "vision": ("vpm", "cw"),
                 "objectives": ("drag", "scuttles"), "fights": ("dpm", "dmg_share", "early_kills", "solo_kills")}


HISTORY_DIR = os.path.join(ROOT, "cache", "history")


def _hist_path(account):
    safe = "".join(c if c.isalnum() else "_" for c in (account or "me").lower())[:60]
    return os.path.join(HISTORY_DIR, safe + ".json")


def load_history(account):
    try:
        with open(_hist_path(account), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_history(account, res):
    """Keeps a light record of every analysed game (stats only, no timelines) for the 30-day progress –
    the review itself only holds the most recent games."""
    hist = load_history(account)
    for g in (res.get("games") or []) + (res.get("other_games") or []):
        if g.get("match_id") and g.get("stats") and is_ranked(g):   # normals never count for progress
            hist[g["match_id"]] = {"game_start": g.get("game_start"), "champion": g.get("champion"),
                                   "role": g.get("role") or "JUNGLE", "win": g.get("win"), "stats": g["stats"]}
    meta_ = hist.pop("__meta", None)
    if len(hist) > 1000:  # the database keeps growing up to 1000 games (~1 year for most players)
        hist = dict(sorted(hist.items(), key=lambda kv: -(kv[1].get("game_start") or 0))[:1000])
    if meta_:
        hist["__meta"] = meta_
    os.makedirs(HISTORY_DIR, exist_ok=True)
    with open(_hist_path(account), "w", encoding="utf-8") as f:
        json.dump(hist, f)
    return hist


ROLE_NAMES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")


def detect_role(cfg, hist):
    """Role played most in the last 20 games (>= 50 %) becomes the main role – unless switched off."""
    recent = sorted((v for k, v in hist.items() if not k.startswith("__") and v.get("role") in ROLE_NAMES),
                    key=lambda v: -(v.get("game_start") or 0))[:20]
    if len(recent) < 5:
        return None
    counts = {}
    for v in recent:
        counts[v["role"]] = counts.get(v["role"], 0) + 1
    role, n = max(counts.items(), key=lambda kv: kv[1])
    det = {"role": role, "games": len(recent), "count": n}
    cfg["role_detected"] = det
    if cfg.get("role_auto", True) and n / len(recent) >= 0.5 and cfg.get("main_role") != role:
        cfg["main_role"] = role
        COACH.pop("plan", None)
        threading.Thread(target=push_role, args=(cfg,), daemon=True).start()
    save_config(cfg)
    return det


def backfill_history(cfg, rid, per_round=20, cap=1000):
    """Grows your game database step by step with older games (stats only, 1 request per game),
    so the coach, progress and role detection get more data over time."""
    from .meta import metrics_of
    hist = load_history(rid)
    meta_ = hist.get("__meta") or {"start": 0, "done": False}
    if meta_.get("done") or len([k for k in hist if not k.startswith("__")]) >= cap:
        return 0
    api = review.RiotAPI(riot_cred(cfg), cfg.get("platform", "euw1"))
    name, tag = rid.split("#", 1)
    acct = api.get(f"/riot/account/v1/accounts/by-riot-id/{urllib.parse.quote(name)}/{urllib.parse.quote(tag)}")
    ids = api.get(f"/lol/match/v5/matches/by-puuid/{acct['puuid']}/ids", {"type": "ranked", "start": meta_["start"], "count": per_round})
    added = 0
    for mid in ids:
        if mid in hist:
            continue
        m = api.get(f"/lol/match/v5/matches/{mid}")
        info = m.get("info", {})
        if info.get("gameDuration", 0) < 5 * 60:
            continue
        me = next((p for p in info.get("participants", []) if p.get("puuid") == acct["puuid"]), None)
        if not me:
            continue
        hist[mid] = {"game_start": info.get("gameStartTimestamp", info.get("gameCreation", 0)) / 1000,
                     "champion": me["championName"], "role": me.get("teamPosition") or "", "win": me["win"],
                     "stats": metrics_of(me, info.get("gameDuration", 0))}
        added += 1
    meta_["start"] += len(ids)
    meta_["done"] = len(ids) < per_round
    hist["__meta"] = meta_
    os.makedirs(HISTORY_DIR, exist_ok=True)
    with open(_hist_path(rid), "w", encoding="utf-8") as f:
        json.dump(hist, f)
    return added


def history_info(rid):
    hist = load_history(rid)
    games = [v for k, v in hist.items() if not k.startswith("__")]
    return {"games": len(games), "oldest": min((g.get("game_start") or 0 for g in games), default=None),
            "complete": (hist.get("__meta") or {}).get("done", False)}


def run_review(cfg):
    """Loads + analyses the recent ranked games of the active account (or the configured Riot ID)."""
    rid = ranked.ACTIVE.get("account") or cfg.get("riot_id", "")
    with LOCK:
        STATE["review_status"] = {"running": True, "done": 0, "total": 0, "account": rid}

    def progress(done, total):
        with LOCK:
            STATE["review_status"] = {"running": True, "done": done, "total": total, "account": rid}
    try:
        try:   # win probability weights fitted on real games by the crawler (else the built-in prior)
            from . import winprob
            ms = META.get("stats")
            winprob.MODEL["m"] = ms.wp_model() if ms is not None and hasattr(ms, "wp_model") else None
        except Exception:  # noqa: BLE001
            pass
        with LOCK:
            prev = STATE.get("review") or {}
        if (prev.get("account") or "").lower() != (rid or "").lower():
            prev = None
        if prev is None:   # games of this account from an earlier switch -> only new games are loaded
            prev = load_review_file(rid)
        res = review.run(riot_cred(cfg), account_platform(cfg, rid), rid, max(30, int(cfg.get("review_games", 30))),
                         progress=progress, prev=prev)
    except Exception as e:
        with LOCK:
            STATE["review_status"] = {"running": False, "error": str(e), "account": rid}
        raise
    res["account"] = rid
    res["analysed_at"] = time.time()
    try:
        detect_role(cfg, save_history(rid, res))
    except OSError:
        pass
    attach_clips(res["games"], recorder.list_sessions())
    with open(REVIEW_CACHE, "w", encoding="utf-8") as f:
        json.dump(res, f)
    try:
        with open(review_file(rid), "w", encoding="utf-8") as f:
            json.dump(res, f)
    except OSError:
        pass
    with LOCK:
        STATE["review"] = res
        STATE["review_status"] = {"running": False, "account": rid, "at": res["analysed_at"]}
    COACH.clear()
    return res


def auto_review_loop(cfg):
    """Coach analyses by itself: at start (if older than 6 h or another account) and every 6 h."""
    time.sleep(25)  # let the client connect first, so the active account is known
    while True:
        try:
            with LOCK:
                rev = STATE.get("review") or {}
                running = (STATE.get("review_status") or {}).get("running")
            rid = ranked.ACTIVE.get("account") or cfg.get("riot_id", "")
            stale = time.time() - rev.get("analysed_at", 0) > 30 * 60  # cheap: only new games are loaded
            other = (rev.get("account") or "").lower() != (rid or "").lower()
            if riot_cred(cfg) and "#" in (rid or "") and not running and (stale or other or not rev.get("games")):
                run_review(cfg)
            if riot_cred(cfg) and "#" in (rid or ""):
                if backfill_history(cfg, rid):
                    detect_role(cfg, load_history(rid))
        except Exception:  # noqa: BLE001 - retried next round
            pass
        time.sleep(600)


def cloud(cfg, method, path, body=None):
    """Small JSON call to our server (only when logged in); used to sync friends + coach summary
    with the mobile app. Never raises – sync is best effort."""
    if not (cfg.get("auth_token") and cfg.get("server_url")):
        return None
    try:
        req = urllib.request.Request(cfg["server_url"].rstrip("/") + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": "Bearer " + cfg["auth_token"], "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read() or b"{}")
    except Exception:  # noqa: BLE001
        return None


RID_RE = __import__("re").compile(r"^[^#]{1,24}#[^#]{1,8}$")


def review_file(rid):
    import re as _re
    slug = _re.sub(r"[^a-z0-9]+", "_", (rid or "").lower()).strip("_")[:40] or "x"
    return os.path.join(os.path.dirname(REVIEW_CACHE), f"review_{slug}.json")


def load_review_file(rid):
    try:
        with open(review_file(rid), encoding="utf-8") as f:
            r = json.load(f)
        return r if (r.get("account") or "").lower() == (rid or "").lower() else None
    except (OSError, ValueError):
        return None


def account_platform(cfg, rid):
    a = next((x for x in cfg.get("accounts") or [] if x.get("rid", "").lower() == (rid or "").lower()), None)
    return (a or {}).get("plat") or cfg.get("platform", "euw1")


PLATFORMS = ["euw1", "eun1", "na1", "kr", "tr1", "br1", "la1", "la2", "oc1", "ru", "jp1", "me1", "sg2", "tw2", "vn2"]
RANK_CACHE = {}
PRANK = {}   # puuid -> (time, short rank) for scoreboards / match history


def ranks_of(cfg, puuids, plat=None):
    """Current Solo/Duo rank of up to 10 players, cached 30 min (Riot has no 'rank at the time of the game')."""
    from concurrent.futures import ThreadPoolExecutor
    api = review.RiotAPI(riot_cred(cfg), plat or cfg.get("platform", "euw1"))

    def one(pu):
        hit = PRANK.get(pu)
        if hit and time.time() - hit[0] < 1800:
            return pu, hit[1]
        try:
            es = api.get_platform(f"/lol/league/v4/entries/by-puuid/{pu}") or []
            e = next((x for x in es if x.get("queueType") == "RANKED_SOLO_5x5"), None) or \
                next((x for x in es if x.get("queueType") == "RANKED_FLEX_SR"), None)
            r = {"tier": e["tier"], "div": e.get("rank"), "lp": e.get("leaguePoints", 0),
                 "flex": e.get("queueType") == "RANKED_FLEX_SR"} if e else {"tier": "UNRANKED"}
        except Exception:  # noqa: BLE001
            return pu, None
        PRANK[pu] = (time.time(), r)
        return pu, r
    with ThreadPoolExecutor(5) as ex:
        return dict(ex.map(one, [p for p in puuids if p][:10]))


def check_account(cfg, rid, plat):
    """Does this Riot ID exist, and on which server does it play LoL? Returns canonical name + platform."""
    import urllib.parse as up
    if not RID_RE.match(rid or ""):
        return {"ok": False, "error": "Format: Name#TAG"}
    n, t = rid.split("#", 1)
    api = review.RiotAPI(riot_cred(cfg), plat or cfg.get("platform", "euw1"))
    try:
        acct = api.get(f"/riot/account/v1/accounts/by-riot-id/{up.quote(n.strip())}/{up.quote(t.strip())}")
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        return {"ok": False, "error": "Konto nicht gefunden – Name und #TAG prüfen" if "404" in msg else f"Riot nicht erreichbar: {msg[:80]}"}
    puuid = acct.get("puuid")
    canon = f"{acct.get('gameName', n)}#{acct.get('tagLine', t)}"
    for p in [plat] + [x for x in PLATFORMS if x != plat]:   # chosen server first, then find the right one
        try:
            review.RiotAPI(riot_cred(cfg), p).get_platform(f"/lol/summoner/v4/summoners/by-puuid/{puuid}")
            return {"ok": True, "rid": canon, "plat": p, "puuid": puuid, "moved": p != plat}
        except Exception:  # noqa: BLE001
            continue
    return {"ok": False, "error": "Riot-Konto gefunden, aber auf keinem LoL-Server gespielt"}


def account_rank(cfg, a):
    """Solo/Duo rank text of one account, cached 5 min."""
    k = a["rid"].lower()
    hit = RANK_CACHE.get(k)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    out = None
    try:
        puuid = a.get("puuid")
        api = review.RiotAPI(riot_cred(cfg), a.get("plat") or cfg.get("platform", "euw1"))
        if not puuid:
            import urllib.parse as up
            n, t = a["rid"].split("#", 1)
            puuid = api.get(f"/riot/account/v1/accounts/by-riot-id/{up.quote(n)}/{up.quote(t)}")["puuid"]
        es = api.get_platform(f"/lol/league/v4/entries/by-puuid/{puuid}") or []
        e = next((x for x in es if x.get("queueType") == "RANKED_SOLO_5x5"), None)
        out = {"tier": e["tier"], "div": e.get("rank"), "lp": e.get("leaguePoints", 0),
               "wins": e.get("wins", 0), "losses": e.get("losses", 0)} if e else {"tier": "UNRANKED"}
    except Exception:  # noqa: BLE001
        out = None
    RANK_CACHE[k] = (time.time(), out)
    return out


def get_accounts(cfg):
    """Main + smurfs (max 5). Merged with the mobile app's list when logged in, so both apps show the same."""
    acc = [a for a in (cfg.get("accounts") or []) if isinstance(a, dict) and RID_RE.match(a.get("rid", ""))]
    r = cloud(cfg, "GET", "/api/sync/accounts") or {}
    for a in r.get("accounts") or []:
        if RID_RE.match(a.get("rid", "")) and all(x["rid"].lower() != a["rid"].lower() for x in acc):
            acc.append({"rid": a["rid"], "plat": a.get("plat") or cfg.get("platform", "euw1")})
    main = cfg.get("riot_id") or ""
    if main and RID_RE.match(main) and all(x["rid"].lower() != main.lower() for x in acc):
        acc.insert(0, {"rid": main, "plat": cfg.get("platform", "euw1")})
    return acc[:5]


def set_accounts(cfg, accounts, main):
    acc, seen = [], set()
    for a in accounts or []:
        rid = (a.get("rid") or "").strip()
        if RID_RE.match(rid) and rid.lower() not in seen:
            seen.add(rid.lower())
            acc.append({"rid": rid, "plat": a.get("plat") or cfg.get("platform", "euw1"),
                        **({"puuid": a["puuid"]} if a.get("puuid") else {})})
    acc = acc[:5]
    cfg["accounts"] = acc
    sel = next((a for a in acc if a["rid"].lower() == (main or "").lower()), acc[0] if acc else None)
    switched = bool(sel and sel["rid"].lower() != (cfg.get("riot_id") or "").lower())
    if sel:
        cfg["riot_id"], cfg["platform"] = sel["rid"], sel["plat"]
    save_config(cfg)
    cloud_bg(cfg, "PUT", "/api/sync/accounts", {"accounts": acc, "main": cfg.get("riot_id")})
    return acc, switched


def cloud_bg(cfg, method, path, body=None):
    threading.Thread(target=cloud, args=(cfg, method, path, body), daemon=True).start()


def mobile_summary(plan):
    keep = ("score", "player_type", "session_task", "focus", "confidence", "games", "account", "scope", "strengths")
    out = {k: plan.get(k) for k in keep if plan.get(k) is not None}
    if plan.get("consistency"):
        out["consistency"] = {k: plan["consistency"].get(k) for k in ("score", "verdict")}
    if (plan.get("tilt") or {}).get("rule"):
        out["tilt"] = {"rule": plan["tilt"]["rule"]}
    prog = []
    for p in plan.get("progress") or []:  # light version for the phone: last 20 values
        if p.get("enough"):
            prog.append({"title": p["title"], "better": p.get("better"), "hit": p.get("hit"), "games": p.get("games"),
                         "target": p.get("target"), "target_txt": p.get("target_txt"),
                         "v": [round(x["v"], 2) for x in p["points"][-20:]], "w": [x["win"] for x in p["points"][-20:]]})
    if prog:
        out["progress"] = prog
    try:  # today's LP change (exact, from the PC's ranked tracker) for the session recap on the phone
        sm = ranked.summary(ranked.load_history(ranked.active_account(plan.get("account"))))
        if sm:
            out["today_lp"], out["lp_day"] = sm.get("today"), time.strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        pass
    out["at"] = time.time()
    return out


def sync_friends(cfg):
    """Friend list PC <-> phone: the side changed last wins (so a friend removed on the phone stays removed)."""
    r = cloud(cfg, "GET", "/api/sync/friends")
    if r is None:
        return
    srv_t = r.get("updated_at") or 0
    if srv_t and srv_t > cfg.get("friends_updated", 0):
        if [f.lower() for f in r.get("friends") or []] != [f.lower() for f in cfg.get("friends", [])]:
            cfg["friends"] = list(r.get("friends") or [])[:50]
        cfg["friends_updated"] = srv_t
        save_config(cfg)
    elif cfg.get("friends_updated", 0) > srv_t or not srv_t:
        res = cloud(cfg, "PUT", "/api/sync/friends", {"friends": cfg.get("friends", [])})
        if res is not None:
            cfg["friends_updated"] = int(time.time())
            save_config(cfg)


def sync_loop(cfg):
    while True:
        time.sleep(300)
        try:
            sync_friends(cfg)
        except Exception:  # noqa: BLE001
            pass


def push_role(cfg):
    """Keeps the main role on the public profile up to date."""
    r = cloud(cfg, "GET", "/api/sync/profile")
    if r is not None and cfg.get("main_role") and (r.get("profile") or {}).get("role") != cfg["main_role"]:
        cloud(cfg, "PUT", "/api/sync/profile", {"profile": {**(r.get("profile") or {}), "role": cfg["main_role"]}})


def pull_notes(cfg):
    """Focus notes written on the phone win if they are newer than the PC's."""
    r = cloud(cfg, "GET", "/api/sync/notes")
    if not r or r.get("notes") is None:
        return
    oc = cfg.setdefault("overlay", {})
    if (r.get("updated_at") or 0) > (oc.get("notes_at") or 0):
        oc["notes"], oc["notes_at"] = r["notes"], r["updated_at"]
        save_config(cfg)


def sync_on_start(cfg):
    """Merges the friend list with the server (phone additions) and publishes the Riot ID."""
    if not cfg.get("auth_token"):
        return
    sync_friends(cfg)
    push_role(cfg)
    pull_notes(cfg)
    me = cloud(cfg, "GET", "/api/me")
    if me is not None and not me.get("riot_id") and "#" in (cfg.get("riot_id") or ""):
        cloud(cfg, "PUT", "/api/me", {"riot_id": cfg["riot_id"]})


def coach_plan(gd, cfg, rev, cache=None):
    from . import coach
    import hashlib
    cache = COACH if cache is None else cache
    games = [g for g in (rev.get("games") or []) + (rev.get("other_games") or []) if is_ranked(g)]   # coach = ranked only
    others = []
    if cfg.get("coach_all_accounts", True):   # smurf games count for the coach too (same player, more data)
        seen = {g.get("match_id") for g in games}
        for a in cfg.get("accounts") or []:
            if a.get("rid", "").lower() == (rev.get("account") or "").lower():
                continue
            r2 = load_review_file(a["rid"]) or {}
            add = [g for g in (r2.get("games") or []) + (r2.get("other_games") or []) if g.get("match_id") not in seen and is_ranked(g)]
            if add:
                others.append(a["rid"])
                games += add
                seen.update(g.get("match_id") for g in add)
    games = sorted(games, key=lambda g: -(g.get("game_start") or 0))
    if not games:
        return {"ready": False, "reason": "Noch keine Games analysiert. Starte die Analyse im Analyse-Tab."}
    ms = meta_stats(gd)
    if not ms:
        return {"ready": False, "reason": "Die Vergleichsdatenbank wird noch geladen."}
    bracket = current_bracket(cfg)
    counts = {}
    for g in games[:30]:
        if g.get("role") not in coach.NOT_FOR_ROLE or not g.get("champion"):
            continue
        key = (g["champion"], g["role"])
        counts[key] = counts.get(key, 0) + 1
    if not counts:
        return {"ready": False, "reason": "Keine Spiele mit verlässlich zugeordneter Rolle vorhanden."}
    revisions = []
    for path in (meta.AGG_PATH, meta.DB_PATH):
        try:
            st = os.stat(path)
            revisions.append((path, st.st_mtime_ns, st.st_size))
        except OSError:
            pass
    cache_key = hashlib.sha256(json.dumps(
        [coach.VERSION, bracket, rev.get("account") or cfg.get("riot_id"), revisions,
         getattr(ms.db, "total_changes", 0), games], sort_keys=True, default=str).encode()).hexdigest()
    cached = cache.get("plan")
    if cached and cached.get("_cache_key") == cache_key and time.time() - cached.get("_cached_at", 0) < 300:
        return cached
    main = max(counts, key=counts.get)
    games = [g for g in games if (g.get("champion"), g.get("role")) == main]
    # Keep AggStats dispatch: champion fallback must retain global role benchmarks.
    benchmark = ms.benchmarks(main[0], main[1], bracket) or ms.benchmarks(None, main[1], bracket)
    plan = coach.analyze([dict(g) for g in games], benchmark, bench_by_champ={main: benchmark})
    plan["roles"] = [main[1]]
    hist = games
    try:
        hist = [v for k, v in load_history(rev.get("account")).items() if not k.startswith("__")]
        for rid2 in others:
            hist += [v for k, v in load_history(rid2).items() if not k.startswith("__")]
        hist = hist or games
        plan["progress"] = coach.progress(hist, plan.get("focus"))
    except Exception:
        plan["progress"] = []
    plan["account"] = rev.get("account") or cfg.get("riot_id")
    plan["accounts_used"] = [plan["account"]] + others
    from .learning import update_task
    plan["session_task"] = update_task(plan["account"], main, plan, games) if plan.get("ready") else None
    try:   # the 3 tracked tasks, checked off automatically after ranked games
        from . import quests
        pref = [m for f in cfg.get("learn_focus") or [] for m in FOCUS_METRICS.get(f, ())]   # questionnaire: "work on first"
        qplan = {**plan, "focus": sorted(plan.get("focus") or [], key=lambda f: 0 if f.get("metric") in pref else 1)} if pref else plan
        plan["quests"] = quests.update(plan["account"], qplan, games, coach._fmt) if plan.get("ready") else None
    except Exception:  # noqa: BLE001
        plan["quests"] = None
    plan["analysis_version"] = coach.VERSION
    plan["_n"], plan["_t"] = len(games), games[0].get("game_start")
    plan["_cache_key"], plan["_cached_at"] = cache_key, time.time()
    if cache is COACH and plan.get("ready"):
        cloud_bg(cfg, "PUT", "/api/sync/coach", {"plan": mobile_summary(plan)})
    cache["plan"] = plan
    return plan


SHARDS = {5008: "Adaptive Kraft", 5005: "Angriffstempo", 5007: "Fähigkeitstempo", 5001: "Leben (skalierend)",
          5011: "Leben", 5002: "Rüstung", 5003: "Magieresistenz", 5010: "Lauftempo", 5013: "Zähigkeit & Verlangsamungsresistenz"}


def rune_tree(gd, page):
    """op.gg-style rune page: every row of both trees, chosen runes marked, plus stat shards."""
    if not page:
        return None
    chosen = set(page["perks"])
    trees = {t["id"]: t for t in gd.runes}

    def tree(tid, rows):
        t = trees.get(tid)
        if not t:
            return None
        return {"id": tid, "name": gd.rune_disp.get(tid, t["name"]), "icon": t.get("icon"),
                "rows": [[{"id": r["id"], "name": gd.rune_disp.get(r["id"], r["name"]), "icon": r.get("icon"),
                           "on": r["id"] in chosen} for r in slot["runes"]] for slot in t["slots"][rows]]}
    return {"primary": tree(page["primary"], slice(0, 4)), "secondary": tree(page["sub"], slice(1, 4)),
            "shards": [SHARDS.get(x, str(x)) for x in page["perks"][6:9]],
            "games": page.get("games"), "winrate": page.get("winrate")}


HIST_CACHE = {}
MCACHE = {}  # meta pages computed in the background -> the Meta tab opens instantly


def _mkey(*k):
    return (META.get("ver", 0), current_bracket_safe()) + k


def current_bracket_safe():
    try:
        return CFG_REF[0] and current_bracket(CFG_REF[0])
    except Exception:  # noqa: BLE001
        return None


CFG_REF = [None]


def cached_tierlist(gd, cfg, role, min_games=20):
    key = _mkey("tier", role, min_games)
    if key not in MCACHE:
        ms = meta_stats(gd)
        if not ms:
            return []
        lst = meta.MetaStats(gd, ms.db).tierlist(min_games=min_games, bracket=current_bracket(cfg), role=role)
        for t in lst:
            c = gd.champ(t["champion"])
            t["name"] = gd.champ_name(c) if c else t["champion"]
        MCACHE[key] = lst
    return MCACHE[key]


def cached_champion(gd, cfg, c, role=None):
    key = _mkey("champ", c["id"], role)
    if key not in MCACHE:
        MCACHE[key] = champion_page(gd, cfg, c, role)
    return MCACHE[key]


def warm_meta(gd, cfg):
    """Pre-computes tier lists (all roles) and the pages of your champions + the top picks of your role."""
    try:
        for role in ("JUNGLE", "TOP", "MIDDLE", "BOTTOM", "UTILITY"):
            cached_tierlist(gd, cfg, role)
        main = cfg.get("main_role") or "JUNGLE"
        # only your own champions: every other champion is downloaded when it shows up in champ select
        refs = list(cfg.get("champion_pool", []))[:3]
        for ref in refs:
            c = gd.champ(ref)
            if c:
                cached_champion(gd, cfg, c, main)
                time.sleep(0.05)  # stay light in the background
    except Exception:  # noqa: BLE001 - only a cache
        pass


def champion_page(gd, cfg, c, role=None):
    """Everything for one champion like on op.gg / Mobalytics – from our own Riot data + the simulation."""
    from . import sim
    ms0 = meta_stats(gd)
    out = {"id": c["id"], "name": gd.champ_name(c), "title": c.get("title", ""), "version": gd.version,
           "tags": c.get("tags", []), "role": role}
    if not ms0:
        out["error"] = "Meta-Datenbank wird noch geladen …"
        return out
    ms = meta.MetaStats(gd, ms0.db)
    role = role or ms.main_role(c["id"]) or "JUNGLE"
    out["role"] = role
    roles = ms.db.execute("SELECT role, COUNT(*) FROM games WHERE champ=? AND role!='' GROUP BY role ORDER BY 2 DESC",
                          (c["id"],)).fetchall()
    out["roles"] = [{"role": r, "games": n} for r, n in roles]
    bracket = current_bracket(cfg)
    ms.role = role
    st = ms.champion(c["id"], bracket=bracket)
    tl = ms.tierlist(min_games=10, bracket=bracket, role=role)
    me = next((t for t in tl if t["champion"] == c["id"]), None)
    out["tier"] = me
    out["role_count"] = len(tl)
    out["stats"] = st

    def item(i):
        return {"id": i, "name": gd.item_name(i)}
    if st.get("enough"):
        out["runes"] = rune_tree(gd, st.get("rune_page"))
        out["keystones"] = [dict(k, icon=gd.rune_icon.get(k["id"])) for k in st.get("keystones", [])]
        out["core"] = st["meta_core"]
        out["boots"] = st.get("meta_boots")
        ms.role = role
        bp = ms.build_path(c["id"], bracket=bracket)
        ms.role = None
        if bp.get("enough"):
            out["core"] = [dict(x, pickrate=x["share"]) for x in bp["core"]]
            out["build_alts"] = bp["alternatives"]
            out["build_exact"] = bool(bp.get("exact"))
            out["late"] = bp["late"]
            if bp.get("boots"):
                out["boots"] = dict(bp["boots"], pickrate=bp["boots"]["share"])
        out["gems"] = st.get("hidden_items", []) + [dict(g, icon=gd.rune_icon.get(g["id"])) for g in st.get("hidden_keystones", [])]
        for m in st.get("worst_matchups", []) + st.get("best_matchups", []):
            e = gd.champ(m.get("enemy"))
            if e:
                m["id"] = e["id"]
                m["name"] = gd.champ_name(e)
    ms.role = None
    b = ms.benchmarks(c["id"], role, bracket)
    if b:
        good = []
        for k in ("jcs10" if role == "JUNGLE" else "cs10", "kp", "vpm", "deaths", "dpm", "gpm"):
            if k in b["dist"]:
                label, higher, unit = meta.METRICS[k]
                good.append({"metric": k, "label": label, "avg": meta.quantile(b["dist"][k], 0.5),
                             "top": meta.quantile(b["dist"][k], 0.75 if higher else 0.25), "unit": unit})
        out["benchmarks"] = {"scope": b["scope"], "games": b["games"], "values": good}
    return out


def meta_stats(gd):
    """Pre-computed server statistics + per-champion downloads (AggStats). Only someone crawling with an own
    developer key still has a full local database."""
    if META["stats"] is None:
        if os.path.exists(meta.AGG_PATH):
            META["stats"] = meta.AggStats(gd)
        elif os.path.exists(meta.DB_PATH):
            META["stats"] = meta.MetaStats(gd)
    return META["stats"]
LOCK = threading.Lock()


def load_config():
    from .paths import ensure_config
    with open(ensure_config(), encoding="utf-8") as f:
        return json.load(f)


STATUS = {"sent": None, "at": 0}


def report_status(cfg, phase, champ=None):
    """Tells the server whether you are playing (friends see it), when it changes or every 90 s."""
    if not cfg.get("auth_token"):
        return
    state = ("ingame" if phase in ("InProgress", "GameStart", "Reconnect") else "champselect" if phase == "ChampSelect"
             else "online")
    key = (state, champ)
    if key == STATUS["sent"] and time.time() - STATUS["at"] < 90:
        return
    if key != STATUS["sent"]:
        STATUS["since"] = int(time.time())
    STATUS["sent"], STATUS["at"] = key, time.time()
    cloud_bg(cfg, "PUT", "/api/sync/status", {"state": state, "champ": champ, "since": STATUS.get("since")})


FRIEND_PRESENCE_AT = 0

def sync_friend_presence(cfg, lcu):
    global FRIEND_PRESENCE_AT
    if not cfg.get("auth_token") or time.time() - FRIEND_PRESENCE_AT < 30:
        return
    FRIEND_PRESENCE_AT = time.time()
    pres, _ = friends.presence(lcu)
    saved = {rid.lower() for rid in cfg.get("friends", [])}
    cloud_bg(cfg, "PUT", "/api/sync/presence", {"presence": {rid: p["status"] for rid, p in pres.items() if rid in saved}})

PUBLIC = {"data": {}, "at": 0}


def public_profiles(cfg):
    """Friends' Jungle Coach profiles (name, picture, text, live status) – refreshed every 60 s in the background."""
    ids = cfg.get("friends", [])
    if ids and cfg.get("auth_token") and time.time() - PUBLIC["at"] > 60:
        PUBLIC["at"] = time.time()

        def job():
            r = cloud(cfg, "GET", "/api/public/profiles?ids=" + urllib.parse.quote(",".join(ids)))
            if r is not None:
                PUBLIC["data"] = r.get("profiles") or {}
        threading.Thread(target=job, daemon=True).start()
    return PUBLIC["data"]


def poll_loop(gd, cfg, lcu):
    from .cue import CueGate

    cue_gate = CueGate()
    last_phase = None
    last_runes_key = None
    last_import = None
    last_rank = 0
    while True:
        try:
            phase = lcu.phase()
            if last_phase == "InProgress" and phase != "InProgress" and riot_cred(cfg):
                def _after_game():  # Riot needs a moment until the match is available – retry until it is there
                    with LOCK:
                        before = set(((STATE.get("review") or {}).get("ids")) or [])
                    for wait in (60, 90, 120, 180, 240, 300, 420):
                        time.sleep(wait)
                        try:
                            res = run_review(cfg)
                        except Exception:  # noqa: BLE001
                            continue
                        if not before or set(res.get("ids") or []) - before:
                            return   # the new game is in
                threading.Thread(target=_after_game, daemon=True).start()
            if last_phase == "InProgress" and phase != "InProgress" and cfg.get("postgame_popup", True):
                try:   # post-game summary: pops up in the app right away, the full analysis fills in later
                    gs = lcu.get("/lol-gameflow/v1/session") or {}
                    gdata = gs.get("gameData") or {}
                    with LOCK:
                        lv = dict(STATE.get("live") or {})
                    gid = gdata.get("gameId")
                    rid_ = ranked.ACTIVE.get("account") or cfg.get("riot_id", "")
                    if lv.get("_standard_rift") is not False and lv.get("me"):
                        with LOCK:
                            STATE["postgame"] = {
                                "key": str(gid or int(time.time())), "at": time.time(),
                                "match_id": f"{account_platform(cfg, rid_).upper()}_{gid}" if gid else None,
                                "queue": (gdata.get("queue") or {}).get("id"), "champion": lv.get("me"), "champ_id": lv.get("my_champ_id"),
                                "kda": lv.get("my_kda"), "cs": lv.get("my_cs"), "game_time": lv.get("game_time"), "cs_per_min": lv.get("cs_per_min"),
                                "role": lv.get("_role"), "mistakes": len(lv.get("mistakes") or []),
                                "gold_diff": lv.get("gold_diff")}
                except Exception:  # noqa: BLE001
                    pass
            if last_phase == "InProgress" and phase != "InProgress" and TAPE["t"] is not None and TAPE["t"].usable:
                threading.Thread(target=instant_report, args=(gd, cfg, lcu, TAPE["t"]), daemon=True).start()
                TAPE["t"] = None   # the next game gets a fresh tape
            if last_phase == "InProgress" and phase != "InProgress":
                cue_gate = CueGate()
            last_phase = phase
            try:
                champ = None
                if phase in ("InProgress", "ChampSelect"):
                    champ = (STATE.get("live") or {}).get("_me_id") or (STATE.get("champ_select") or {}).get("my_champion_id")
                report_status(cfg, phase, champ)
                sync_friend_presence(cfg, lcu)
            except Exception:  # noqa: BLE001
                pass
            cs = live_state = None
            if phase == "ChampSelect":
                acc_ = ranked.ACTIVE.get("account") or cfg.get("riot_id", "")
                if HIST_CACHE.get("acc") != acc_ or time.time() - HIST_CACHE.get("at", 0) > 600:
                    HIST_CACHE.update(acc=acc_, at=time.time(),
                                      games=[v for k, v in load_history(acc_).items() if not k.startswith("__")])
                LCU_REF["lcu"] = lcu
                cs = champselect.analyze(gd, lcu.champ_select(), cfg, meta_stats(gd), current_bracket(cfg),
                                         HIST_CACHE.get("games"))
                # auto-import runes: again whenever champion or enemy jungler (matchup) changes
                skip = {x.lower() for x in cfg.get("runes_skip") or []}
                if cs:
                    cs["runes_skipped"] = (cs.get("my_champion") or "").lower() in skip
                if cs and cs.get("runes") and cfg.get("auto_import_runes", True) and not cs["runes_skipped"]:
                    key = (cs["my_champion"], tuple(sorted(cs.get("enemies", []))))  # re-push on every new enemy
                    if key != last_runes_key:
                        r = cs["runes"]
                        res = lcu.set_rune_page(f"JC {key[0]}", r["primaryStyleId"], r["subStyleId"],
                                                r["selectedPerkIds"])
                        cs["runes_imported"] = not (res or {}).get("error")
                        n = cs.get("enemies_locked", 0)
                        cs["runes_import_msg"] = (res or {}).get("error") or (
                            "Final gesetzt – gegen alle 5 Gegner" if n >= 5 else f"Gesetzt ({n}/5 Gegner bekannt, wird aktualisiert)")
                        last_import = cs["runes_import_msg"]
                        last_runes_key = key
                    else:
                        cs["runes_import_msg"] = last_import
                if cs:
                    auto_items_spells(cfg, gd, lcu, cs, AUTO_DONE)
            else:
                last_runes_key = None
                AUTO_DONE.clear()
            if phase not in ("InProgress", "ChampSelect") and time.time() - last_rank > 60:
                last_rank = time.time()
                ranked.snapshot(lcu)
            data = live.fetch()
            if data:
                try:
                    from . import instant
                    TAPE["t"] = TAPE["t"] or instant.Tape()
                    TAPE["t"].feed(gd, data)
                except Exception:  # noqa: BLE001 - the report is extra, never break the live loop
                    pass
                presets = dict(cfg.get("champion_presets", {}))
                with LOCK:
                    last_cs = STATE.get("champ_select") or {}
                if last_cs.get("build") and last_cs.get("my_champion"):
                    cid = gd.champ(last_cs["my_champion"]) or gd.champ_by_name.get(last_cs["my_champion"].lower())
                    if cid and cid["id"] not in presets:  # keep data-driven core from champ select in game
                        presets[cid["id"]] = {"core": [gd.items[c["id"]]["name"] for c in last_cs["build"]["core"]
                                                       if c["id"] in gd.items],
                                              "why": {gd.items[c["id"]]["name"]: c.get("why") for c in last_cs["build"]["core"]
                                                      if c["id"] in gd.items and c.get("why")}}
                def preset_for(cid, _p=presets):
                    if cid in _p:
                        return _p[cid]
                    ms = meta_stats(gd)
                    if not ms:
                        return None
                    if cid not in BUILD_CACHE:
                        try:
                            bp = ms.build_path(cid, bracket=current_bracket(cfg))
                            BUILD_CACHE[cid] = {"core": [gd.items[x["id"]]["name"] for x in bp.get("core", [])
                                                         if x["id"] in gd.items],
                                                "why": {gd.items[x["id"]]["name"]: f"{x['share']}% bauen es als {x['step']}. Item"
                                                        + (f" · {x['winrate']}% WR" if x.get("winrate") is not None else "")
                                                        for x in bp.get("core", []) if x["id"] in gd.items and x.get("share")}
                                                } if bp.get("enough") else None
                        except Exception:  # noqa: BLE001
                            BUILD_CACHE[cid] = None
                    return BUILD_CACHE[cid]
                live_state = live.analyze(gd, data, cfg.get("timers"), preset_for)
                if live_state:
                    try:
                        from . import hud
                        plan = COACH.get("plan") or {}
                        f = (plan.get("focus") or [None])[0]
                        focus = {"title": f["title"], "target": f["target"]} if f else None
                        step = ((last_cs.get("gameplan") or {}).get("steps") or [None])[0]
                        role = live_state.get("_role") or cfg.get("main_role") or "JUNGLE"
                        key = (live_state.get("_me_id"), role)
                        if key not in GPM_BENCH:
                            GPM_BENCH[key] = None
                            try:
                                ms = meta_stats(gd)
                                b = ms.benchmarks(None, role, current_bracket(cfg)) if ms and key[0] else None
                                g = (b or {}).get("dist", {}).get("gpm")
                                if g:
                                    GPM_BENCH[key] = {"p25": meta.quantile(g, 0.25), "p50": meta.quantile(g, 0.5)}
                            except Exception:  # noqa: BLE001
                                pass
                        live_state["hud"] = hud.build(live_state, gd, live_state.get("_gold"), live_state.get("_owned") or [],
                                                      focus, step, GPM_BENCH.get(key), role, OVERLAY.get("pick"),
                                                      set((cfg.get("overlay") or {}).get("hide") or []), cue_gate=cue_gate)
                    except Exception as e:  # noqa: BLE001
                        live_state["hud"] = {"error": str(e)}
            # ---- automatic recording + mistake clips
            rec = REC["obj"] = REC["obj"] or recorder.Recorder(cfg)
            if live_state and not rec.active and rec.cfg["enabled"]:
                rec.start(live_state["_t"])
            if live_state and rec.active:
                rec.note(live_state["mistakes"], {"champion": live_state["me"]})
            if not live_state and rec.active:
                threading.Thread(target=rec.stop, daemon=True).start()  # cutting clips takes a moment
            if not live_state:
                OVERLAY["pick"] = None  # next game starts with the build path again
            with LOCK:
                STATE["phase"] = "InGame" if live_state else (phase or "Client nicht gefunden")
                if cs:
                    STATE["champ_select"] = cs
                elif phase not in ("ChampSelect", "GameStart", "InProgress") and not live_state:
                    STATE["champ_select"] = None  # keep last champ select visible during the game
                STATE["live"] = live_state
                STATE["recording"] = rec.active
                STATE["error"] = None
        except Exception as e:  # keep running, show error in UI
            with LOCK:
                STATE["error"] = f"{type(e).__name__}: {e}"
            traceback.print_exc()
        time.sleep(2)



def instant_report(gd, cfg, lcu, tape):
    """Game over: build the report right away from the recorded game + the client's end-of-game stats.
    Riot's Match-v5 fills in positions/real gold later (merged when the page is opened)."""
    from . import instant
    gs, eog = {}, None
    for _ in range(20):   # the client needs a few seconds until the end-of-game block is there
        try:
            gs = lcu.get("/lol-gameflow/v1/session") or gs
            e = lcu.get("/lol-end-of-game/v1/eog-stats-block")
            if isinstance(e, dict) and e.get("teams"):
                eog = e
                break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(3)
    gdata = (gs or {}).get("gameData") or {}
    gid = gdata.get("gameId") or (eog or {}).get("gameId")
    rid = ranked.ACTIVE.get("account") or cfg.get("riot_id", "")
    mid = f"{account_platform(cfg, rid).upper()}_{gid}" if gid else None
    queue = (gdata.get("queue") or {}).get("id")
    try:
        rep = instant.build(tape, gd, eog, mid, queue, key=str(gid or int(time.time())), account=rid)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return
    if not rep:
        return
    instant.save(rep)
    with LOCK:
        pg = STATE.get("postgame") or {}
        if pg.get("key") == rep["key"] or not pg:
            STATE["postgame"] = {**pg, "key": rep["key"], "at": pg.get("at") or time.time(), "match_id": mid, "queue": queue,
                                 "champion": rep["champion"], "report": rep["key"]}
        else:
            STATE["postgame"] = {**pg, "report": rep["key"]}


def report_view(cfg, key):
    """A saved report + its clips (cut after the game) + Riot's data once it is in + the 2-minute review."""
    from . import instant, lernen
    rep = instant.load(key)
    if not rep:
        return None
    try:
        attach_clips([rep], recorder.list_sessions())
    except Exception:  # noqa: BLE001
        pass
    with LOCK:
        rv = STATE.get("review") or {}
    if not rep.get("complete") and rep.get("match_id"):
        g = next((x for x in (rv.get("games") or []) + (rv.get("other_games") or []) if x.get("match_id") == rep["match_id"]), None)
        if g:
            instant.merge_riot(rep, g)
            instant.save(rep)
            attach_clips([rep], recorder.list_sessions())
    rep["clips_pending"] = bool(REC.get("obj") and getattr(REC["obj"], "active", False)) or (
        rep.get("session_id") is None and time.time() - rep.get("at", 0) < 180 and (cfg.get("recording") or {}).get("enabled", True))
    try:
        data = lernen.load(rep.get("account") or rv.get("account") or cfg.get("riot_id", ""))
        rep["review"] = None if rep.get("match_id") in data.get("reviews", {}) else lernen.review_item(rep)
    except Exception:  # noqa: BLE001
        rep["review"] = None
    return rep

def attach_clips(games, sessions):
    """Recording sessions start a bit after Riot's gameStartTimestamp (loading screen)."""
    for g in games:
        best = min(sessions, key=lambda s: abs(s["start_wall"] - g.get("game_start", 0)), default=None)
        if best and abs(best["start_wall"] - g.get("game_start", 0)) < 600:
            g["session_id"], g["clips"] = best["id"], best["clips"]
            enrich_clips(g["clips"], g.get("deaths") or [])
            good = [h for h in g.get("highlights") or [] if h.get("good") and (h.get("wp") or 0) >= 3]
            if good and not any(c.get("type") == "highlight" for c in best["clips"]):
                threading.Thread(target=recorder.add_highlight_clips, args=(best["id"], good), daemon=True).start()


def enrich_clips(clips, deaths):
    """Clip analysis: a death clip gets the real context from Riot's timeline – where, how many enemies,
    level gap, what it cost – and a lesson that fits exactly this death instead of a generic tip."""
    for c in clips or []:
        if c.get("type") != "death":
            continue
        d = min(deaths, key=lambda x: abs(x["t"] - c.get("t", 0)), default=None)
        if not d or abs(d["t"] - c.get("t", 0)) > 10:
            continue
        facts = [d["zone_de"], f"{d['enemies']} Gegner beteiligt"]
        facts_en = [d["zone_en"], f"{d['enemies']} enemies involved"]
        if d.get("lvl_diff") is not None and d["lvl_diff"] <= -1:
            facts.append(f"{-d['lvl_diff']} Level hinter {d.get('killer') or 'dem Killer'}")
            facts_en.append(f"{-d['lvl_diff']} levels behind {d.get('killer') or 'the killer'}")
        if d.get("cost"):
            facts.append("danach verloren: " + ", ".join(d["cost"]))
            facts_en.append("lost afterwards: " + ", ".join(d.get("cost_en") or d["cost"]))
        c.update({"why": " · ".join(facts), "why_en": " · ".join(facts_en), "tip": d["lesson"], "tip_en": d["lesson_en"],
                  "severity": d["severity"]})


def poll_login(cfg, base, lid, tries=100):
    """Login without a redirect to localhost: the server keeps the session under a random id until we fetch it
    (firewalls, IPv6 'localhost', browser settings can block http://127.0.0.1 callbacks on Windows)."""
    for _ in range(tries):
        time.sleep(3)
        if cfg.get("_login_lid_done") == lid:
            return
        try:
            with urllib.request.urlopen(f"{base}/auth/poll?lid={lid}", timeout=10) as r:
                tok = json.loads(r.read().decode("utf-8")).get("token") or ""
        except Exception as e:  # noqa: BLE001
            from .paths import log_error
            log_error("login poll", e)
            continue
        if tok.count(".") == 2:
            cfg["auth_token"] = tok
            save_config(cfg)
            profile._mem.clear()
            sync_on_start(cfg)
            return


def _q_rule(account, lang):
    try:
        from . import lernen
        r = lernen.active_rule(account)
        return ((r.get("text_en") if lang == "en" else r.get("text")) or "")[:110] if r else None
    except Exception:  # noqa: BLE001
        return None


def _remind_points(oc, lang):
    """The 3 points of the in-game ping reminder: your own text if you wrote some, otherwise the learnings of
    your latest analysed game (German or English)."""
    own = [str(x).strip()[:90] for x in (oc.get("remind_points") or []) if str(x).strip()]
    if own:
        return own[:3]
    rv = STATE.get("review") or {}
    rule_txt = None
    try:   # your own if-then rule from the 2-minute review always comes first
        from . import lernen
        r = lernen.active_rule(rv.get("account") or "")
        if r:
            rule_txt = (r.get("text_en") if lang == "en" else r.get("text"))[:90]
    except Exception:  # noqa: BLE001
        pass
    if rule_txt:
        own = [rule_txt]
    games = [(g.get("game_start") or 0, (g.get("deep") or {}).get("learnings")) for g in rv.get("games") or []]
    games += [(g.get("game_start") or 0, g.get("learnings")) for g in rv.get("other_games") or []]
    for _, lrn in sorted(games, key=lambda x: -x[0]):
        if lrn and lrn.get("lessons"):
            out = []
            for les in lrn["lessons"][:3]:
                txt = (les.get("text_en") if lang == "en" else None) or les.get("text") or ""
                for pre in ("Nächstes Game: ", "Next game: ", "Beibehalten: ", "Keep it up: "):
                    txt = txt.replace(pre, "")
                txt = txt.split(". ")[0].rstrip(".")[:90]   # the first sentence fits a glance in game
                out.append(txt[:1].upper() + txt[1:])
            return (own + out)[:3]
    return own[:3]


def make_handler(gd, cfg, lcu):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_file(self, fp, ctype):
            """Streams a file with HTTP range support – the video player can jump anywhere instantly
            instead of downloading the whole recording first."""
            size = os.path.getsize(fp)
            start, end = 0, size - 1
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
                a, _, b = rng[6:].split(",")[0].partition("-")
                try:
                    if a:
                        start = int(a)
                        end = int(b) if b else end
                    elif b:
                        start = max(0, size - int(b))
                except ValueError:
                    start, end = 0, size - 1
                end = min(end, size - 1)
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Cache-Control", "max-age=3600")
            self.end_headers()
            try:
                with open(fp, "rb") as f:
                    f.seek(start)
                    left = end - start + 1
                    while left > 0:
                        chunk = f.read(min(1 << 20, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except (ConnectionResetError, BrokenPipeError):
                pass  # the player cancelled this request (normal while seeking)

        def _remote_ok(self):
            """Phone/WLAN access (allow_phone) only with the pairing key: the local server can read your data,
            change settings and start things, so nobody else in the network may use it."""
            ip = (self.client_address or ("127.0.0.1",))[0]
            if ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
                return True
            import hmac
            key = cfg.get("phone_key") or ""
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got = self.headers.get("X-Moosi-Key") or (q.get("k") or [""])[0]
            if key and got and hmac.compare_digest(key, got):
                return True
            self._send(403, {"error": "Zugriff aus dem Netzwerk nur mit Kopplungs-Schlüssel"})
            return False

        def do_GET(self):
            if not self._remote_ok():
                return
            if self.path == "/api/update/status":
                from . import updater
                return self._send(200, updater.STATUS)
            if self.path == "/api/update":
                from . import updater
                return self._send(200, updater.check())
            if self.path == "/patch_config.json":
                from .timing import OBJECTIVES
                return self._send(200, OBJECTIVES)
            if self.path in ("/i18n_en.js", "/coaching-score.js", "/coaching-view.js"):
                with open(os.path.join(STATIC, self.path[1:]), "rb") as f:
                    return self._send(200, f.read(), "application/javascript")
            if self.path in ("/", "/index.html"):
                with open(os.path.join(STATIC, "index.html"), "rb") as f:
                    return self._send(200, f.read(), "text/html")
            if self.path in tuple(f"/moosi/{n}.webp" for n in ("body", "head", "logo", "proud", "worried", "sleepy", "scene")):
                with open(os.path.join(STATIC, "moosi", self.path.rsplit("/", 1)[1]), "rb") as f:
                    return self._send(200, f.read(), "image/webp")
            if self.path == "/api/state":
                with LOCK:
                    from . import i18n
                    light = {k: v for k, v in STATE.items() if k != "review"}  # big analysis is loaded separately
                    return self._send(200, dict(light, version=gd.version, lang=i18n.LANG["code"],
                                                ov_hide=(cfg.get("overlay") or {}).get("hide", [])))
            if self.path == "/api/review-data":
                with LOCK:
                    return self._send(200, STATE.get("review") or {})
            if self.path.startswith("/icon/item/"):  # item icon for the overlay (cached once per patch)
                iid = self.path.rsplit("/", 1)[-1].split("?")[0]
                if not iid.isdigit():
                    return self._send(404, {"error": "bad id"})
                d = os.path.join(ROOT, "cache", "icons")
                fp = os.path.join(d, f"{gd.version}_{iid}.png")
                if not os.path.exists(fp):
                    try:
                        os.makedirs(d, exist_ok=True)
                        with urllib.request.urlopen(f"https://ddragon.leagueoflegends.com/cdn/{gd.version}/img/item/{iid}.png",
                                                    timeout=5) as r:
                            data = r.read()
                        with open(fp, "wb") as f:
                            f.write(data)
                    except Exception:  # noqa: BLE001
                        return self._send(404, {"error": "icon not available"})
                return self._send_file(fp, "image/png")
            if self.path == "/api/overlay":  # tiny payload, polled every second by the in-game overlay
                from . import i18n
                with LOCK:
                    lv = STATE.get("live")
                    small = {"hud": lv.get("hud"), "game_time": lv.get("game_time"), "cs_per_min": lv.get("cs_per_min"),
                             "t": lv.get("_t"), "deaths": lv.get("deaths"), "dead": lv.get("dead")} if lv else None
                try:   # tracked tasks for the Tab window (+ live value of this game where possible)
                    from . import quests as _q
                    qs = _q.current(ranked.ACTIVE.get("account") or cfg.get("riot_id", ""))
                    out_q = []
                    for q in qs[:3]:
                        lv_txt, lv_ok = _q.live_value(q, lv or {}, OVERLAY.setdefault("qlive", {})) if lv else (None, None)
                        out_q.append({"label": q["label"], "target_txt": q["target_txt"], "hits": q["hits"], "results": [r["ok"] for r in q["results"]],
                                      "live": lv_txt, "live_ok": lv_ok, "level": q["level"]})
                    if small is not None:
                        small["quests"] = out_q
                        r_ = _q_rule(ranked.ACTIVE.get("account") or cfg.get("riot_id", ""), i18n.LANG["code"])
                        if r_:
                            small["rule"] = r_
                except Exception:  # noqa: BLE001
                    pass
                if small and small.get("hud") and time.time() - OVERLAY.get("clip_flash", 0) < 3:
                    small["hud"] = {**small["hud"], "now": {"text": "Clip saved – it shows up in Analyse after the game" if i18n.LANG["code"] == "en"
                                                            else "Clip gespeichert – kommt nach dem Game in die Analyse", "tone": "good"}}
                oc = cfg.get("overlay", {})
                return self._send(200, {"live": small, "lang": i18n.LANG["code"], "ov_hide": oc.get("hide", []),
                                        "notes": oc.get("notes", ""),
                                        "remind": {"on": bool(oc.get("remind", False)), "secs": oc.get("remind_secs", 8),
                                                   "points": _remind_points(oc, i18n.LANG["code"]) if oc.get("remind") else []},
                                        "sound": {"on": oc.get("sound", False), "every": oc.get("sound_every", 60),
                                                  "volume": oc.get("sound_volume", 0.5), "death": oc.get("sound_death", True)},
                                        "ov": {"mode": oc.get("mode", "always"), "opacity": oc.get("bg_opacity", 0.72),
                                               "size": oc.get("size", 1.0), "move": OVERLAY["move"],
                                               "pick": OVERLAY["pick"]}})
            if urllib.parse.urlsplit(self.path).path == "/api/live-player":
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                rid = (q.get("riot_id") or [""])[0]
                with LOCK:
                    roster = (STATE.get("live") or {}).get("roster", {})
                if not any(p.get("riot_id") == rid for team in roster.values() for p in team):
                    return self._send(404, {"error": "Spieler nicht im aktuellen Spiel sichtbar."})
                cred = riot_cred(cfg)
                if not cred:
                    return self._send(400, {"error": NO_CRED})
                try:
                    prof = profile.fetch(cred, cfg.get("platform", "euw1"), rid, gd, 10, "all")
                except Exception:
                    return self._send(502, {"error": "Spielerdaten gerade nicht verfügbar."})
                return self._send(200, {"ranks": prof.get("ranks", {}), "games": (prof.get("games") or [])[:10]})
            if self.path.startswith("/api/profile"):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rid = (q.get("riot_id") or [cfg.get("riot_id", "")])[0].strip()
                if not riot_cred(cfg):
                    return self._send(400, {"error": NO_CRED})
                if "#" not in rid:
                    return self._send(400, {"error": "Riot ID im Format Name#TAG eingeben."})
                queue = (q.get("queue") or ["all"])[0]
                if q.get("all"):
                    profile.load_all(riot_cred(cfg), cfg.get("platform", "euw1"), rid, gd, queue)
                try:
                    prof = profile.fetch(riot_cred(cfg), cfg.get("platform", "euw1"), rid, gd,
                                         int(cfg.get("profile_games", 20)), queue, more=bool(q.get("more")))
                except review.RiotNotFound:
                    return self._send(404, {"error": f"Spieler „{rid}“ nicht gefunden. Riot ID genau wie im Client "
                                                     f"(Name#TAG) und Region {cfg.get('platform', 'euw1')} prüfen."})
                except Exception as e:
                    return self._send(500, {"error": str(e)})
                solo = prof["ranks"].get("solo")
                if solo:  # feed this account's LP tracker without client (each account has its own history)
                    class _FromApi:
                        def get(self, _p):
                            return {"queueMap": {"RANKED_SOLO_5x5": {"tier": solo["tier"], "division": solo["division"],
                                    "leaguePoints": solo["lp"], "wins": solo["wins"], "losses": solo["losses"]}}}
                    ranked.snapshot(_FromApi(), account=rid)
                res = {k: v for k, v in prof.items() if not k.startswith("_")}
                res["load_all"] = profile.LOAD_ALL.get((rid.lower(), queue if queue in profile.FILTERS else "all"))
                return self._send(200, res)
            if self.path.startswith("/api/login"):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                prov = (q.get("provider") or ["discord"])[0]
                if prov not in ("discord", "google") or not cfg.get("server_url"):
                    return self._send(400, {"error": "Anmeldung ist noch nicht eingerichtet."})
                port = cfg.get("port", 8765)
                cb = urllib.parse.quote(f"http://127.0.0.1:{port}/auth/callback", safe="")
                import secrets
                import webbrowser
                lid = secrets.token_urlsafe(32)
                base = cfg["server_url"].rstrip("/")
                webbrowser.open(f"{base}/auth/{prov}?redirect={cb}&lid={lid}")
                threading.Thread(target=poll_login, args=(cfg, base, lid), daemon=True).start()
                return self._send(200, {"ok": True})
            if self.path.startswith("/auth/callback"):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                tok = (q.get("token") or [""])[0]
                if tok.count(".") == 2:
                    cfg["auth_token"] = tok
                    save_config(cfg)
                    profile._mem.clear()
                    threading.Thread(target=sync_on_start, args=(cfg,), daemon=True).start()
                    body = "<h1>Angemeldet ✓</h1><p>Du kannst dieses Fenster schließen und zu Moosi zurückkehren.</p>"
                else:
                    body = "<h1>Anmeldung fehlgeschlagen</h1><p>Bitte in der App erneut versuchen.</p>"
                html = ("<!doctype html><meta charset=utf-8><title>Moosi</title><body style='font:16px -apple-system,"
                        "Segoe UI,sans-serif;text-align:center;padding:80px;background:#f5f5f7'>" + body)
                return self._send(200, html.encode("utf-8"), "text/html")
            if self.path == "/api/account":
                if not cfg.get("auth_token") or not cfg.get("server_url"):
                    return self._send(200, {"logged_in": False, "server": bool(cfg.get("server_url"))})
                try:
                    req = urllib.request.Request(cfg["server_url"].rstrip("/") + "/api/me",
                                                 headers={"Authorization": "Bearer " + cfg["auth_token"]})
                    with urllib.request.urlopen(req, timeout=10) as r:
                        me = json.loads(r.read().decode("utf-8"))
                    return self._send(200, {"logged_in": True, "server": True, **me})
                except urllib.error.HTTPError as e:
                    if e.code == 401:
                        cfg.pop("auth_token", None)
                        save_config(cfg)
                    return self._send(200, {"logged_in": False, "server": True, "error": f"Sitzung ungültig ({e.code})"})
                except Exception:
                    return self._send(200, {"logged_in": True, "server": True, "offline": True})
            if urllib.parse.urlparse(self.path).path == "/api/coaching-match":
                import re
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                mid = (q.get("id") or [""])[0]
                cred = riot_cred(cfg)
                if not cred or not re.fullmatch(r"[A-Z0-9]+_\d+", mid):
                    return self._send(400, {"error": "Ungültige Match-Anfrage"})
                try:
                    coaching_input = profile.coaching_input(cred, cfg.get("platform", "euw1"), mid)
                except Exception:
                    return self._send(502, {"error": "Match-Timeline gerade nicht erreichbar"})
                return self._send(200, coaching_input)
            if self.path.startswith("/api/match"):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    det = profile.match_detail(riot_cred(cfg), cfg.get("platform", "euw1"),
                                               q["id"][0], (q.get("puuid") or [""])[0], gd)
                    return self._send(200, det)
                except Exception as e:
                    return self._send(500, {"error": str(e)})
            if self.path.startswith("/api/test-key"):
                return self._test_key(None)
            if self.path.startswith("/api/death-bench"):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                try:
                    b = meta_stats(gd).death_benchmark((q.get("role") or ["JUNGLE"])[0], current_bracket(cfg))
                except Exception:  # noqa: BLE001 - no data yet
                    b = None
                return self._send(200, {"bench": b})
            if self.path.startswith("/api/ranked"):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                accs = ranked.accounts()
                acc = ((q.get("account") or [""])[0] or ranked.active_account(cfg.get("riot_id")) or
                       (accs[0] if accs else "")).lower()
                with LOCK:
                    rev = STATE.get("review") or {}
                games = rev.get("games", [])
                ms = meta_stats(gd)
                pool_worst = []
                if ms:
                    for ref in cfg.get("champion_pool", [])[:5]:
                        c = gd.champ(ref)
                        if c:
                            st = ms.champion(c["id"], bracket=current_bracket(cfg))
                            if st.get("enough"):
                                pool_worst.append({"champion": gd.champ_name(c), "worst": st["worst_matchups"][:3]})
                return self._send(200, {"summary": ranked.summary(ranked.load_history(acc)),
                                        "account": acc, "accounts": accs,
                                        "improvements": ranked.improvements(games),
                                        "own_matchups": ranked.own_matchups(games), "games": len(games),
                                        "pool_worst": pool_worst})
            if self.path == "/api/champions":
                return self._send(200, sorted(({"id": c["id"], "name": gd.champ_name(c)} for c in gd.champ_by_id.values()),
                                              key=lambda x: x["name"]))
            if self.path.startswith("/api/tierlist"):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                role = (q.get("role") or ["JUNGLE"])[0].upper()
                ms = meta_stats(gd)
                if not ms:
                    return self._send(200, {"role": role, "list": []})
                lst = cached_tierlist(gd, cfg, role, int((q.get("min") or [20])[0]))
                return self._send(200, {"role": role, "list": lst, "patch": ms.current_patch(),
                                        "bracket": current_bracket(cfg), "version": gd.version})
            if self.path.startswith("/api/champion"):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                ref = (q.get("id") or [""])[0]
                c = gd.champ(ref) or gd.champ_by_name.get(ref.lower())
                if not c:
                    return self._send(404, {"error": f"Champion „{ref}“ nicht gefunden"})
                return self._send(200, cached_champion(gd, cfg, c, (q.get("role") or [""])[0].upper() or None))
            if self.path.startswith("/api/sim"):
                from jc import sim
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                champ_ref = (q.get("champ") or [""])[0]
                c = gd.champ(champ_ref) or gd.champ_by_name.get(champ_ref.lower())
                if not c:
                    return self._send(400, {"error": "Champion unbekannt"})
                enemies = [e["id"] for e in (gd.champ(x) or gd.champ_by_name.get(x.lower())
                                             for x in ((q.get("enemies") or [""])[0]).split(",") if x) if e]
                ms = meta_stats(gd)
                ms2 = meta.MetaStats(gd, ms.db) if ms else None
                if not sim.load():
                    sim.refresh(force=True)
                try:
                    res = sim.recommend(c["id"], enemies, (q.get("role") or [None])[0] or None, meta_stats=ms2,
                                        bracket=current_bracket(cfg))
                except Exception as e:  # noqa: BLE001
                    return self._send(500, {"error": str(e)})
                return self._send(200, res)
            if self.path == "/api/meta":
                ms = meta_stats(gd)
                cr = META["crawler"]
                out = {"crawler": cr.state if cr else {"running": False, "message": "bereit", "matches": 0},
                       "total": ms.total() if ms else 0, "patch": ms.current_patch() if ms else None,
                       "bracket": current_bracket(cfg), "champions": [], "tierlist": [], "cloud": meta_cloud.STATE}
                if ms:
                    b = current_bracket(cfg)
                    out["tierlist"] = [dict(t, name=gd.champ_name(gd.champ(t["champion"])))
                                       for t in ms.tierlist(bracket=b)[:15]]
                    for ref in cfg.get("champion_pool", []):
                        c = gd.champ(ref)
                        if c:
                            out["champions"].append(dict(ms.champion(c["id"], bracket=b), name=gd.champ_name(c)))
                return self._send(200, out)
            if self.path == "/api/config":
                safe = {k: cfg.get(k) for k in EDITABLE}
                key = safe.get("riot_api_key") or ""
                safe["riot_api_key_set"] = key.startswith("RGAPI-") and "xxxx" not in key
                safe["riot_api_key"] = ""
                safe["server_url"] = cfg.get("server_url", "")
                return self._send(200, safe)
            if self.path == "/api/learn":   # the learning loop for the Coach page
                from . import lernen
                with LOCK:
                    rv = STATE.get("review") or {}
                games = sorted([g for g in (rv.get("games") or []) + (rv.get("other_games") or []) if is_ranked(g)],
                               key=lambda g: -(g.get("game_start") or 0))
                acc = rv.get("account") or cfg.get("riot_id", "")
                try:
                    rec = ranked.summary(ranked.load_history(acc)).get("recent") or []
                except Exception:  # noqa: BLE001
                    rec = []
                return self._send(200, lernen.state(acc, games, rec))
            if self.path.startswith("/api/ranks?"):
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                ids = [x for x in (qs.get("ids", [""])[0]).split(",") if x]
                return self._send(200, ranks_of(cfg, ids, (qs.get("plat") or [None])[0]))
            if self.path == "/api/accounts/ranks":
                acc = get_accounts(cfg)
                return self._send(200, {a["rid"]: account_rank(cfg, a) for a in acc})
            if self.path == "/api/accounts":
                return self._send(200, {"accounts": get_accounts(cfg), "main": cfg.get("riot_id"), "all": cfg.get("coach_all_accounts", True),
                                        "client": ranked.ACTIVE.get("account")})
            if self.path == "/api/sessions":
                return self._send(200, recorder.list_sessions())
            if self.path.startswith("/api/report?"):
                key = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("key") or [""])[0]
                rep = report_view(cfg, key)
                return self._send(200 if rep else 404, rep or {"error": "Bericht nicht gefunden"})
            if self.path == "/api/reports":
                from . import instant
                return self._send(200, instant.list_reports())
            if self.path.startswith("/clips/"):
                parts = urllib.parse.unquote(self.path.split("?")[0]).split("/")
                if len(parts) == 4 and ".." not in parts[2] + parts[3] and parts[3].endswith((".mp4", ".jpg")):
                    fp = os.path.join(recorder.REC_DIR, parts[2], parts[3])
                    if os.path.exists(fp):
                        return self._send_file(fp, "video/mp4" if fp.endswith(".mp4") else "image/jpeg")
                return self._send(404, {"error": "Clip nicht gefunden"})
            if self.path.startswith("/api/review"):
                if not riot_cred(cfg):
                    return self._send(400, {"error": NO_CRED})
                if "#" not in (ranked.ACTIVE.get("account") or cfg.get("riot_id", "")):
                    return self._send(400, {"error": "Riot ID fehlt – trag sie in den Einstellungen ein (Name#TAG)."})
                try:
                    return self._send(200, run_review(cfg))
                except Exception as e:
                    return self._send(500, {"error": str(e)})
            if self.path == "/api/friends":
                return self._send(200, friends.listing(cfg, gd, riot_cred(cfg), lcu, pub=public_profiles(cfg), self_id=ranked.active_account(cfg.get("riot_id")) or cfg.get("riot_id")))
            if self.path == "/api/my-profile":
                if not cfg.get("auth_token"):
                    return self._send(200, {"login": False})
                r = cloud(cfg, "GET", "/api/sync/profile")
                return self._send(200, {"login": True, "profile": (r or {}).get("profile"), "ok": r is not None,
                                        "history": history_info(ranked.ACTIVE.get("account") or cfg.get("riot_id", "")),
                                        "role_detected": cfg.get("role_detected"), "role_auto": cfg.get("role_auto", True)})
            if self.path.startswith("/api/friend-coach"):
                q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                rid = (q.get("riot_id") or [""])[0]
                st = friends.coach_state(rid)
                if q.get("start") and riot_cred(cfg) and friends.valid(rid):
                    st = friends.start_coach(cfg, gd, riot_cred(cfg), rid,
                                             lambda rev: coach_plan(gd, cfg, rev, cache={}))
                    st = {k: v for k, v in st.items() if not k.startswith("_")}
                return self._send(200, st)
            if self.path.startswith("/api/coach"):
                with LOCK:
                    rev = STATE.get("review") or {}
                try:
                    return self._send(200, coach_plan(gd, cfg, rev))
                except Exception as e:
                    from .paths import log_error
                    log_error("coach_plan", e)
                    return self._send(500, {"ready": False, "error": str(e), "reason": "Der Coaching-Plan konnte nicht geladen werden."})
            self._send(404, {"error": "not found"})

        def _test_key(self, new_key):
            steps = []
            key = (new_key or riot_cred(cfg) or "").strip()
            api = review.RiotAPI(key, cfg.get("platform", "euw1"))
            try:
                api.get_platform("/lol/status/v4/platform-data")
                steps.append({"ok": True, "text": f"API Key gültig, Server {cfg.get('platform', 'euw1')} erreichbar"})
                if new_key and new_key != cfg.get("riot_api_key"):
                    cfg["riot_api_key"] = new_key
                    cfg.pop("_key_from_build", None)
                    save_config(cfg)
                    steps.append({"ok": True, "text": "Neuer Key gespeichert"})
                rid = cfg.get("riot_id", "")
                if "#" in rid:
                    n, t = rid.split("#", 1)
                    try:
                        api.get(f"/riot/account/v1/accounts/by-riot-id/{urllib.parse.quote(n)}/{urllib.parse.quote(t)}")
                        steps.append({"ok": True, "text": f"Account {rid} gefunden"})
                    except review.RiotNotFound:
                        steps.append({"ok": False, "text": f"Account {rid} nicht gefunden – Schreibweise/TAG prüfen"})
                else:
                    steps.append({"ok": False, "text": "Riot ID fehlt (Format Name#TAG)"})
            except Exception as e:
                steps.append({"ok": False, "text": str(e)})
            return self._send(200, {"steps": steps})

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}

        def do_POST(self):
            if not self._remote_ok():
                return
            if self.path in ("/api/learn/review", "/api/learn/card"):
                from . import lernen
                b = self._body()
                with LOCK:
                    rv = STATE.get("review") or {}
                acc = rv.get("account") or cfg.get("riot_id", "")
                with lernen._LOCK:
                    data = lernen.load(acc)
                    if self.path == "/api/learn/review":
                        g = next((x for x in (rv.get("games") or []) + (rv.get("other_games") or []) if x.get("match_id") == b.get("match_id")), None)
                        if g is None:   # instant report: review right after the game, before Riot's data is in
                            from . import instant
                            g = instant.by_match(b.get("match_id"))
                            if g:
                                attach_clips([g], recorder.list_sessions())
                        item = lernen.review_item(g) if g else None
                        if not item:
                            return self._send(404, {"error": "Game nicht gefunden"})
                        res = {"rule": lernen.submit_review(data, item, int(b.get("option", -1)))}
                    else:
                        res = lernen.answer_card(data, b.get("id"), b.get("type")) or {"error": "Karte nicht gefunden"}
                    lernen.save(acc, data)
                return self._send(200, res)
            if self.path == "/api/accounts/check":
                b = self._body()
                return self._send(200, check_account(cfg, (b.get("rid") or "").strip(), b.get("plat")))
            if self.path == "/api/accounts":   # main + smurfs; choosing one makes it the shown account
                b = self._body()
                acc, switched = set_accounts(cfg, b.get("accounts"), b.get("main"))
                if switched:
                    ranked.ACTIVE["account"] = cfg["riot_id"]   # until the client logs into another account
                    with LOCK:
                        STATE["review"] = load_review_file(cfg["riot_id"])   # instantly, then only new games
                    COACH.clear()
                    profile._mem.clear()
                    threading.Thread(target=lambda: run_review(cfg), daemon=True).start()
                return self._send(200, {"accounts": acc, "main": cfg.get("riot_id"), "switched": switched})
            if self.path == "/api/runes/apply":   # manual: set the recommended runes now (auto import off)
                with LOCK:
                    cs = STATE.get("champ_select")
                if not cs or not cs.get("runes"):
                    return self._send(200, {"ok": False, "error": "Kein Champ Select mit Runen-Empfehlung aktiv"})
                r = cs["runes"]
                res = LCU_REF["lcu"].set_rune_page(f"JC {cs['my_champion']}", r["primaryStyleId"], r["subStyleId"],
                                                   r["selectedPerkIds"]) if LCU_REF.get("lcu") else {"error": "Client nicht verbunden"}
                err = (res or {}).get("error")
                return self._send(200, {"ok": not err, "error": err})
            if self.path == "/api/clip-mark":   # hotkey in game -> remember this moment as a clip
                rec = REC.get("obj")
                with LOCK:
                    t = (STATE.get("live") or {}).get("_t")
                ok = bool(rec and rec.active and t is not None and rec.mark(t))
                if ok:
                    OVERLAY["clip_flash"] = time.time()
                return self._send(200, {"ok": ok})
            if self.path == "/api/refresh":
                friends.SUMMARY.clear()
                COACH.clear()
                PUBLIC["at"] = 0
                profile.REFRESH_UNTIL = time.time() + 60
                profile._mem.clear()
                return self._send(200, {"ok": True})
            if self.path == "/api/update/install":   # one click: download, install silently, restart
                from . import updater
                if updater.STATUS.get("phase") in ("download", "install"):
                    return self._send(200, {"ok": True})

                def _quit():
                    for p in updater.OVERLAY_PROCS:
                        try:
                            p.terminate()
                        except Exception:  # noqa: BLE001
                            pass
                    try:
                        recorder_obj = REC.get("obj")
                        if recorder_obj and recorder_obj.active:
                            recorder_obj.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    os._exit(0)
                threading.Thread(target=updater.download_and_install, args=(_quit,), daemon=True).start()
                return self._send(200, {"ok": True})
            if self.path == "/api/update/open":
                from . import updater
                import webbrowser
                info = updater.check()
                if not info.get("available"):
                    return self._send(409, {"error": "Kein Update verfügbar."})
                opened = webbrowser.open(info["url"])
                return self._send(200 if opened else 500, {"ok": opened, "error": None if opened else "Browser konnte nicht geöffnet werden."})
            if self.path in ("/api/logout", "/api/delete-account"):
                if self.path == "/api/delete-account" and cfg.get("auth_token"):
                    try:
                        req = urllib.request.Request(cfg["server_url"].rstrip("/") + "/api/me", method="DELETE",
                                                     headers={"Authorization": "Bearer " + cfg["auth_token"]})
                        urllib.request.urlopen(req, timeout=10).read()
                    except Exception as e:
                        return self._send(500, {"error": f"Konto konnte nicht gelöscht werden: {e}"})
                cfg.pop("auth_token", None)
                save_config(cfg)
                profile._mem.clear()
                return self._send(200, {"ok": True})
            if self.path == "/api/my-avatar":
                r = cloud(cfg, "PUT", "/api/sync/avatar", {"data": self._body().get("data", "")})
                return self._send(200 if r and r.get("ok") else 400, r or {"error": "Server nicht erreichbar"})
            if self.path == "/api/my-profile":
                prof = self._body().get("profile") or {}
                prof["role"] = cfg.get("main_role") or prof.get("role")  # main role is shown on the profile
                r = cloud(cfg, "PUT", "/api/sync/profile", {"profile": prof})
                return self._send(200 if r is not None else 502, r or {"error": "Server nicht erreichbar"})
            if self.path == "/api/friends":
                body = self._body()
                if body.get("add"):
                    if not friends.add(cfg, body["add"]):
                        return self._send(400, {"error": "Riot ID im Format Name#TAG eingeben."})
                if body.get("remove"):
                    friends.remove(cfg, body["remove"])
                cfg["friends_updated"] = int(time.time())
                save_config(cfg)
                cloud_bg(cfg, "PUT", "/api/sync/friends", {"friends": cfg.get("friends", [])})
                return self._send(200, friends.listing(cfg, gd, riot_cred(cfg), lcu, pub=public_profiles(cfg), self_id=ranked.active_account(cfg.get("riot_id")) or cfg.get("riot_id")))
            if self.path == "/api/recording":  # clips on/off, sound, how many games are kept
                b = self._body()
                rc = cfg.setdefault("recording", {})
                for k in ("enabled", "audio"):
                    if isinstance(b.get(k), bool):
                        rc[k] = b[k]
                if isinstance(b.get("keep_games"), int):
                    rc["keep_games"] = max(1, min(10, b["keep_games"]))
                save_config(cfg)
                if REC.get("obj"):
                    REC["obj"].cfg.update({k: rc[k] for k in ("enabled", "audio", "keep_games") if k in rc})
                return self._send(200, {"enabled": rc.get("enabled", True), "audio": rc.get("audio", True),
                                        "keep_games": rc.get("keep_games", 3)})
            if self.path == "/api/overlay-settings":
                from . import i18n
                b = self._body()
                oc = cfg.setdefault("overlay", {})
                if b.get("mode") in ("always", "tab"):
                    oc["mode"] = b["mode"]
                if isinstance(b.get("size"), (int, float)):
                    oc["size"] = max(0.7, min(1.6, float(b["size"])))
                if isinstance(b.get("opacity"), (int, float)):
                    oc["bg_opacity"] = max(0.2, min(1.0, float(b["opacity"])))
                if isinstance(b.get("x"), int) and isinstance(b.get("y"), int):
                    oc["x"], oc["y"], oc["abs"] = b["x"], b["y"], True
                if "move" in b:
                    OVERLAY["move"] = bool(b["move"])
                hide = set(oc.get("hide") or [])
                for key in ("gold_diff", "enemy_jg", "timers"):   # single overlay parts on/off
                    if key in b:
                        (hide.discard if b[key] else hide.add)(key)
                if "riot_safe" in b:   # one switch: only what Riot allows for overlays
                    # objective timers stay: dragon/baron kills are announced to everyone, the timer is not hidden info
                    hide = (hide | {"enemy_jg"}) if b["riot_safe"] else (hide - {"enemy_jg"})   # gold = item value from the Tab scoreboard, always allowed
                oc["hide"] = sorted(hide)
                if isinstance(b.get("notes"), str):   # own focus notes, shown in game while Tab is held
                    oc["notes"], oc["notes_at"] = b["notes"][:500], int(time.time())
                    cloud_bg(cfg, "PUT", "/api/sync/notes", {"notes": oc["notes"]})
                if "sound" in b:
                    oc["sound"] = bool(b["sound"])
                if isinstance(b.get("sound_every"), (int, float)):
                    oc["sound_every"] = int(max(15, min(900, b["sound_every"])))
                if isinstance(b.get("sound_volume"), (int, float)):
                    oc["sound_volume"] = max(0.05, min(1.0, float(b["sound_volume"])))
                if "sound_death" in b:
                    oc["sound_death"] = bool(b["sound_death"])
                if "remind" in b:   # in-game reminder with 3 points on every ping (off by default)
                    oc["remind"] = bool(b["remind"])
                if isinstance(b.get("remind_points"), list):
                    oc["remind_points"] = [str(x).strip()[:90] for x in b["remind_points"][:3]]
                if isinstance(b.get("remind_secs"), (int, float)):
                    oc["remind_secs"] = int(max(4, min(20, b["remind_secs"])))
                if "pick" in b:  # item chosen in the Tab picker (None = back to the build path)
                    OVERLAY["pick"] = int(b["pick"]) if str(b.get("pick") or "").isdigit() else None
                save_config(cfg)
                return self._send(200, {"mode": oc.get("mode", "always"), "opacity": oc.get("bg_opacity", 0.72),
                                        "size": oc.get("size", 1.0), "move": OVERLAY["move"], "hide": oc.get("hide", []),
                                        "notes": oc.get("notes", ""), "sound": oc.get("sound", False), "sound_every": oc.get("sound_every", 60),
                                        "sound_volume": oc.get("sound_volume", 0.5), "sound_death": oc.get("sound_death", True),
                                        "remind": bool(oc.get("remind", False)), "remind_points": oc.get("remind_points", ["", "", ""]),
                                        "remind_secs": oc.get("remind_secs", 8), "remind_auto": _remind_points({}, i18n.LANG["code"])})
            if self.path == "/api/clip-feedback":
                b = self._body()
                ok = recorder.set_feedback(b.get("sid"), b.get("file"), b.get("verdict"))
                return self._send(200 if ok else 400, {"ok": ok, "stats": recorder.feedback_stats()})
            if self.path == "/api/test-key":
                return self._test_key(self._body().get("riot_api_key"))
            if self.path == "/api/config":
                body = self._body()
                for k in EDITABLE:
                    if k in body and not (k == "riot_api_key" and not body[k]):
                        cfg[k] = body[k].strip() if isinstance(body[k], str) else body[k]
                if body.get("riot_api_key"):
                    cfg.pop("_key_from_build", None)  # user's own key wins over the built-in one
                    # also store it for this account on the server, so the phone app can use it too
                    k = (cfg.get("riot_api_key") or "").strip()
                    threading.Thread(target=cloud, args=(cfg, "PUT", "/api/sync/riotkey", {"key": k}), daemon=True).start()
                save_config(cfg)
                if any(k in body for k in ("learn_focus", "main_role", "champion_pool")):
                    COACH.clear()   # tasks follow the new questionnaire answers
                return self._send(200, {"ok": True})
            if self.path == "/api/meta/crawl":
                if not (cfg.get("riot_api_key") or "").startswith("RGAPI-"):
                    return self._send(400, {"error": "Die Daten kommen automatisch aus der Cloud-Datenbank. Eigenes Sammeln nur mit eigenem Entwickler-Key."})
                cr = META["crawler"] = META["crawler"] or meta.Crawler(cfg)
                if cr.state["running"]:
                    cr.stop()
                    return self._send(200, {"running": False})
                cr.state["matches"] = 0
                cr.start()
                META["stats"] = None  # reopen after new data
                return self._send(200, {"running": True})
            if self.path == "/api/apply-runes":
                with LOCK:
                    cs = STATE.get("champ_select")
                if not cs or not cs.get("runes"):
                    return self._send(400, {"error": "Erst Champion wählen."})
                r = cs["runes"]
                res = lcu.set_rune_page(f"JC {cs['my_champion']}", r["primaryStyleId"], r["subStyleId"],
                                        r["selectedPerkIds"])
                return self._send(200 if res and not res.get("error") else 400, res or {"error": "Client nicht erreichbar"})
            self._send(404, {"error": "not found"})
    return H


def start(cfg=None):
    """Starts data loading, polling and the local server in background threads. Returns URL."""
    cfg = cfg or load_config()
    print("Lade Spieldaten (Data Dragon)…")
    from . import i18n
    i18n.setup(cfg)
    gd = GameData(cfg.get("display_language") or i18n.ddragon_locale())
    print(f"Patch {gd.version} geladen.")
    deep.BENCH = lambda champ, role: (lambda ms: ms.benchmarks(None, role, current_bracket(cfg)) if ms else None)(meta_stats(gd))
    lcu = LCU(cfg.get("league_path"))
    if os.path.exists(REVIEW_CACHE):
        try:
            with open(REVIEW_CACHE, encoding="utf-8") as f:
                STATE["review"] = json.load(f)
        except (OSError, ValueError):
            pass
    threading.Thread(target=poll_loop, args=(gd, cfg, lcu), daemon=True).start()

    CFG_REF[0] = cfg

    def cloud_loop():
        from jc import sim
        first = True
        while True:
            sim.refresh()  # patch data for the build simulation (once a day)
            if meta_cloud.update(cfg, max_age_h=1):  # new cloud data every hour (crawler publishes hourly)
                META["stats"] = None  # reopen with the new games
                META["ver"] = META.get("ver", 0) + 1
                MCACHE.clear()
                first = True
            if first:
                ms = meta_stats(gd)
                if isinstance(ms, meta.AggStats):
                    meta_cloud.prefetch_pool(cfg, ms)
                warm_meta(gd, cfg)  # Meta tab ready without waiting
                first = False
            time.sleep(900)
    threading.Thread(target=cloud_loop, daemon=True).start()
    threading.Thread(target=auto_review_loop, args=(cfg,), daemon=True).start()
    threading.Thread(target=sync_on_start, args=(cfg,), daemon=True).start()
    threading.Thread(target=sync_loop, args=(cfg,), daemon=True).start()
    port = cfg.get("port", 8765)
    host = "0.0.0.0" if cfg.get("allow_phone", False) else "127.0.0.1"
    if cfg.get("allow_phone") and not cfg.get("phone_key"):
        import secrets
        cfg["phone_key"] = secrets.token_urlsafe(16)   # pairing key for every request from the network
        save_config(cfg)
    srv = ThreadingHTTPServer((host, port), make_handler(gd, cfg, lcu))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://localhost:{port}"
    print(f"Moosi läuft: {url}")
    return url


def main():
    start()
    threading.Event().wait()


if __name__ == "__main__":
    main()

