"""League Client (LCU) API – official local REST API of the running client.

Used for champ select and for writing rune pages. Only talks to 127.0.0.1.
"""
import base64
import json
import os
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.request

# Riot uses a self-signed cert on localhost; verification is skipped ONLY for 127.0.0.1.
_LOCAL_CTX = ssl.create_default_context()
_LOCAL_CTX.check_hostname = False
_LOCAL_CTX.verify_mode = ssl.CERT_NONE

DEFAULT_PATHS = [r"C:\Riot Games\League of Legends", r"D:\Riot Games\League of Legends"]


def _from_lockfile(paths):
    for p in paths:
        lf = os.path.join(p, "lockfile")
        if os.path.exists(lf):
            try:
                with open(lf, encoding="utf-8") as f:
                    _name, _pid, port, pw, proto = f.read().strip().split(":")
                return int(port), pw
            except (OSError, ValueError):
                continue
    return None


_last_ps = 0.0


def _from_process():
    # Fallback only: ask Windows for the League client command line, hidden and at most every 15 s
    global _last_ps
    if os.name != "nt" or time.time() - _last_ps < 15:
        return None
    _last_ps = time.time()
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"name='LeagueClientUx.exe'\" | "
             "Select-Object -ExpandProperty CommandLine"],
            capture_output=True, text=True, timeout=8,
            creationflags=0x08000000, startupinfo=si).stdout  # CREATE_NO_WINDOW
    except (OSError, subprocess.SubprocessError):
        return None
    port = re.search(r"--app-port=(\d+)", out)
    tok = re.search(r"--remoting-auth-token=([\w-]+)", out)
    return (int(port.group(1)), tok.group(1)) if port and tok else None


class LCU:
    def __init__(self, league_path=None):
        self.paths = ([league_path] if league_path else []) + DEFAULT_PATHS
        self.port = self.auth = None

    def connect(self):
        creds = _from_lockfile(self.paths) or _from_process()
        if not creds:
            self.port = None
            return False
        self.port, pw = creds
        self.auth = "Basic " + base64.b64encode(f"riot:{pw}".encode()).decode()
        return True

    def request(self, method, path, body=None):
        if not self.port and not self.connect():
            return None
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"https://127.0.0.1:{self.port}{path}", data=data, method=method,
                                     headers={"Authorization": self.auth, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, context=_LOCAL_CTX, timeout=4) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            self.port = None  # client closed or restarted -> reconnect next time
            return None

    def get(self, path):
        return self.request("GET", path)

    # ---- convenience ----------------------------------------------------
    def phase(self):
        return self.get("/lol-gameflow/v1/gameflow-phase")

    def champ_select(self):
        return self.get("/lol-champ-select/v1/session")

    def set_item_set(self, champ_key, title, blocks):
        """Puts a Moosi item set for this champion into the shop (top of the list). Only Moosi's own sets
        (title starting with "Moosi") are replaced – your own sets stay untouched."""
        me = self.get("/lol-summoner/v1/current-summoner") or {}
        sid = me.get("summonerId")
        if not sid:
            return {"error": "Client-Konto nicht gefunden"}
        cur = self.get(f"/lol-item-sets/v1/item-sets/{sid}/sets") or {}
        sets = [x for x in cur.get("itemSets") or [] if not str(x.get("title", "")).startswith("Moosi")]
        import uuid
        new = {"title": title[:60], "type": "custom", "map": "any", "mode": "any", "priority": False, "sortrank": 0,
               "startedFrom": "blank", "associatedChampions": [int(champ_key)], "associatedMaps": [11],
               "preferredItemSlots": [], "uid": str(uuid.uuid4()),
               "blocks": [{"type": t[:40], "hideIfSummonerSpell": "", "showIfSummonerSpell": "",
                           "items": [{"id": str(i), "count": 1} for i in ids]} for t, ids in blocks if ids]}
        body = {"accountId": cur.get("accountId") or me.get("accountId"), "itemSets": [new] + sets,
                "timestamp": int(time.time() * 1000)}
        r = self.request("PUT", f"/lol-item-sets/v1/item-sets/{sid}/sets", body)
        return r if isinstance(r, dict) and r.get("error") else {"ok": True}

    def set_spells(self, spell_a, spell_b):
        """Sets your two summoner spells in champ select; keeps the side your Flash is on."""
        sess = self.champ_select() or {}
        cell = sess.get("localPlayerCellId")
        me = next((m for m in sess.get("myTeam") or [] if m.get("cellId") == cell), None)
        if not me:
            return {"error": "Nicht im Champ Select"}
        cur = (me.get("spell1Id"), me.get("spell2Id"))
        want = {spell_a, spell_b}
        if set(cur) == want:
            return {"ok": True, "unchanged": True}
        other = (want - {4}).pop() if 4 in want else spell_b
        if 4 in want and cur[1] == 4:
            s1, s2 = other, 4
        elif 4 in want:
            s1, s2 = 4, other
        else:
            s1, s2 = spell_a, spell_b
        r = self.request("PATCH", "/lol-champ-select/v1/session/my-selection", {"spell1Id": s1, "spell2Id": s2})
        return r if isinstance(r, dict) and r.get("error") else {"ok": True}

    def set_rune_page(self, name, primary, sub, perks):
        pages = self.get("/lol-perks/v1/pages") or []
        mine = [p for p in pages if p.get("name", "").startswith("JC ") and p.get("isDeletable")]
        for p in mine:
            self.request("DELETE", f"/lol-perks/v1/pages/{p['id']}")
        inv = self.get("/lol-perks/v1/inventory") or {}
        editable = [p for p in (self.get("/lol-perks/v1/pages") or []) if p.get("isDeletable")]
        if inv.get("ownedPageCount") is not None and len(editable) >= inv["ownedPageCount"]:
            # never delete the user's own pages
            return {"error": "Alle Runenseiten belegt – lösche eine Seite oder nenne sie 'JC ...', "
                             "dann überschreibt das Tool nur diese."}
        return self.request("POST", "/lol-perks/v1/pages", {
            "name": name[:25], "primaryStyleId": primary, "subStyleId": sub,
            "selectedPerkIds": perks, "current": True})
