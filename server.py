#!/usr/bin/env python3
"""BFO Mission Builder — local web app.

Standalone: Python 3 and a browser, nothing else.  No pip install, no Node, no
network, and no copy of the game server.  All reference data comes from
`data/*.json` (see bundle.py); your work is saved as one file per dungeon under
`missions/`.

    python server.py            # then open http://localhost:8777

Environment:
    BFO_PORT        listen port (default 8777)
    BFO_DATA_DIR    reference bundle (default ./data)
    BFO_MISSIONS    contribution directory (default ./missions)
"""

import json
import os
import re
import shutil
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bundle   # noqa: E402
import build    # noqa: E402  (shared validation + filenames)

WEB_DIR = os.path.join(HERE, "web")
MISSIONS_DIR = os.environ.get("BFO_MISSIONS", os.path.join(HERE, "missions"))
BACKUP_DIR = os.path.join(HERE, ".backups")
PORT = int(os.environ.get("BFO_PORT", "8777"))


# ---------------------------------------------------------------------------
# Contribution files
# ---------------------------------------------------------------------------

def _all_missions():
    """Every mission across every contribution file, with its source file."""
    out = []
    for fn, payload in build.load_contributions():
        rows = payload.get("missions") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            continue
        for m in rows:
            m["_file"] = fn
            out.append(m)
    out.sort(key=lambda m: m.get("id") or 0)
    return out


def _group_by_dungeon(missions):
    """Split a flat mission list into {dungeon_id: [missions]}.

    The dungeon is the contribution unit, so a save has to route each mission
    to its own file rather than dumping everything into one.  Missions the game
    data does not know (custom ids) land in dungeon 0.
    """
    index = bundle.mission_index()
    groups = {}
    for m in missions:
        info = index.get(m.get("id"))
        did = info["dungeon_id"] if info else 0
        groups.setdefault(did, []).append(m)
    return groups


def _save_missions(missions):
    """Write missions back out, one file per dungeon.  Returns the file list."""
    os.makedirs(MISSIONS_DIR, exist_ok=True)
    groups = _group_by_dungeon(missions)

    written = []
    for did, rows in sorted(groups.items()):
        fn = build.dungeon_filename(did) if did else "000000-custom.json"
        path = os.path.join(MISSIONS_DIR, fn)
        if os.path.isfile(path):
            os.makedirs(BACKUP_DIR, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            shutil.copy2(path, os.path.join(BACKUP_DIR, "%s.%s" % (fn, stamp)))

        d = bundle.dungeons().get(did, {})
        clean = []
        for m in sorted(rows, key=lambda x: x.get("id") or 0):
            m = {k: v for k, v in m.items() if not k.startswith("_")}
            clean.append(m)
        payload = {
            "dungeon_id": did,
            "dungeon": d.get("name", ""),
            "area": d.get("area", ""),
            "subsystem": d.get("subsystem", ""),
            "missions": clean,
        }
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        written.append(fn)

    # A dungeon whose last mission was deleted leaves a stale file behind.
    keep = set(written)
    for fn in os.listdir(MISSIONS_DIR):
        if fn.endswith(".json") and not fn.startswith("_") and fn not in keep:
            os.remove(os.path.join(MISSIONS_DIR, fn))
    return written


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass    # quiet; the console is for our own messages

    def _send_json(self, payload, code=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, msg, code=400):
        self._send_json({"error": msg}, code)

    def _send_file(self, path):
        if not os.path.isfile(path):
            self.send_error(404, "Not found")
            return
        ctype = {".html": "text/html", ".js": "application/javascript",
                 ".css": "text/css", ".json": "application/json"}.get(
            os.path.splitext(path)[1], "application/octet-stream")
        with open(path, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", "%s; charset=utf-8" % ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        route = parsed.path
        try:
            if route in ("/", "/index.html"):
                return self._send_file(os.path.join(WEB_DIR, "index.html"))
            if route in ("/app.js", "/style.css"):
                return self._send_file(os.path.join(WEB_DIR, route.lstrip("/")))

            if route == "/api/meta":
                return self._send_json(bundle.meta())
            if route == "/api/units":
                return self._send_json(bundle.units())
            if route == "/api/items":
                return self._send_json(bundle.items())
            if route == "/api/ais":
                return self._send_json(bundle.ai_records())
            if route == "/api/areas":
                return self._send_json(bundle.area_tree())
            if route == "/api/missions":
                return self._send_json(_all_missions())
            if route == "/api/drop-tables":
                area = parse_qs(parsed.query).get("area", [None])[0]
                t = bundle.drop_tables()
                return self._send_json(t.get(str(area), {}) if area else t)
            if route == "/api/mission-template":
                mid = parse_qs(parsed.query).get("mission", [None])[0]
                if not mid:
                    return self._error("missing ?mission=<id>")
                t = dict(bundle.mission_templates().get(str(mid), {}))
                if t:
                    names = {u["id"]: u["name"] for u in bundle.units()}
                    for m in t.get("monsters", []):
                        m["name"] = names.get(m.get("unit_id"), "")
                    for c in t.get("captures", []):
                        c["name"] = names.get(c.get("unit_id"), "")
                return self._send_json(t)
            if route == "/api/default-drops":
                q = parse_qs(parsed.query)
                mid = q.get("mission", [None])[0]
                if not mid:
                    return self._error("missing ?mission=<id>")
                return self._send_json(
                    _default_drops(mid, int(q.get("weight", ["10"])[0])))
            if route == "/api/mission-mst":
                mid = parse_qs(parsed.query).get("id", [None])[0]
                info = bundle.mission_index().get(int(mid)) if mid else None
                return self._send_json({
                    "zel": info["zel"], "karma": info["karma"],
                    "exp": info["exp"], "energy_cost": info["energy_cost"],
                } if info else {})
            self.send_error(404, "Not found")
        except Exception as ex:
            self._error("%s: %s" % (type(ex).__name__, ex), 500)

    def do_POST(self):
        route = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except Exception as ex:
            return self._error("Bad JSON: %s" % ex)
        try:
            if route == "/api/missions":
                if not isinstance(payload, list):
                    return self._error("Expected a JSON array of missions")
                written = _save_missions(payload)
                return self._send_json({"ok": True, "count": len(payload),
                                        "files": written})
            if route == "/api/build":
                files = build.load_contributions()
                problems = build.validate(files)
                errs = [p for p in problems if p[0] == "error"]
                if not errs:
                    missions, units, added = build.build(files)
                    build.write_progress(files, missions)
                return self._send_json({
                    "ok": not errs,
                    "problems": [{"level": l, "file": f, "message": m}
                                 for l, f, m in problems],
                })
            self.send_error(404, "Not found")
        except Exception as ex:
            self._error("%s: %s" % (type(ex).__name__, ex), 500)


def _default_drops(mission_id, weight=10):
    """TreasureDrop rows for a mission, from its area's material table."""
    info = bundle.mission_index().get(int(mission_id))
    if not info:
        return {"mission_id": mission_id, "items": [],
                "note": "mission id not in the game's mission table"}
    table = bundle.drop_tables().get(str(info["area_id"]))
    if not table:
        return {"mission_id": mission_id, "area_id": info["area_id"],
                "area": info["area"], "items": [],
                "note": "no drop data recorded for this area"}
    items = [{
        "target_type": 4, "target_id": str(it["item_id"]),
        "name": it.get("name", ""), "weight": weight, "amount": 1,
        "sources": it.get("locations", []),
    } for it in table.get("items", [])]
    return {
        "mission_id": mission_id, "area_id": info["area_id"],
        "area": table.get("area", info["area"]),
        "land_id": table.get("land_id", info["land_id"]),
        "items": items,
        "note": ("uniform weights — the source records which materials drop in "
                 "an area, not their rates"),
    }


def main():
    missing = [f for f in ("units.json", "areas.json")
               if not os.path.isfile(os.path.join(bundle.DATA_DIR, f))]
    if missing:
        print("ERROR: the reference bundle is incomplete — missing %s"
              % ", ".join(missing))
        print("       expected in %s (see EXPORTING.md)" % bundle.DATA_DIR)
        return 1
    print("BFO Mission Builder")
    print("  reference data : %s (%d units, %d missions)"
          % (bundle.DATA_DIR, len(bundle.units()), len(bundle.mission_index())))
    print("  your missions  : %s (%d file(s))"
          % (MISSIONS_DIR, len(build.load_contributions())))
    print("  open           : http://localhost:%d" % PORT)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
