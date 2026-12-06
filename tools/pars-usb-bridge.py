#!/usr/bin/env python3
"""Pars AI USB bridge: lets the Pars AI web page install an APK on a phone connected to THIS computer.

Needs `adb` (Android platform-tools). Usage:
    python pars-usb-bridge.py --origin http://localhost:8000
Paste the printed token into the Pars AI page. Only the origins you list may talk to this bridge.
"""
import argparse, hmac, http.server, json, os, secrets, shutil, subprocess, sys, tempfile
from urllib.parse import parse_qs, urlparse

ap = argparse.ArgumentParser()
ap.add_argument("--origin", action="append", help="allowed web origin, e.g. https://ai.example.com (repeatable)")
ap.add_argument("--port", type=int, default=8777)
ap.add_argument("--adb", default=shutil.which("adb") or "adb")
args = ap.parse_args()
ORIGINS = set(args.origin or ["http://localhost:8000", "http://127.0.0.1:8000"])
TOKEN = secrets.token_urlsafe(16)
MAX = 400 * 1024 * 1024


def adb(*a, timeout=180):
    try:
        r = subprocess.run([args.adb, *a], capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, (r.stdout + r.stderr).strip()
    except FileNotFoundError:
        return False, "adb not found. Install Android platform-tools and add it to PATH."
    except subprocess.TimeoutExpired:
        return False, "timeout"


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        o = self.headers.get("Origin", "")
        if o in ORIGINS:
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Vary", "Origin")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def allowed(self):
        return self.headers.get("Origin", "") in ORIGINS and hmac.compare_digest(self.headers.get("X-Token", ""), TOKEN)

    def do_OPTIONS(self):
        ok = self.headers.get("Origin", "") in ORIGINS
        self.send_response(204 if ok else 403)
        if ok:
            self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Access-Control-Allow-Headers", "x-token, content-type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self.allowed():
            return self.send(403, {"ok": False, "output": "forbidden (wrong origin or token)"})
        if urlparse(self.path).path != "/devices":
            return self.send(404, {"ok": False, "output": "not found"})
        ok, out = adb("devices")
        devs = [l.split("\t")[0] for l in out.splitlines()[1:] if l.endswith("\tdevice")]
        unauth = [l.split("\t")[0] for l in out.splitlines()[1:] if l.endswith("\tunauthorized")]
        self.send(200, {"ok": ok, "devices": devs, "unauthorized": unauth, "output": out})

    def do_POST(self):
        u = urlparse(self.path)
        if not self.allowed():
            return self.send(403, {"ok": False, "output": "forbidden (wrong origin or token)"})
        if u.path != "/install":
            return self.send(404, {"ok": False, "output": "not found"})
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= MAX:
            return self.send(413, {"ok": False, "output": "bad size"})
        serial = parse_qs(u.query).get("serial", [""])[0]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "app.apk")
            left = n
            with open(path, "wb") as f:
                while left:
                    chunk = self.rfile.read(min(1 << 20, left))
                    if not chunk:
                        return self.send(400, {"ok": False, "output": "upload cut off"})
                    f.write(chunk)
                    left -= len(chunk)
            cmd = (["-s", serial] if serial else []) + ["install", "-r", path]
            ok, out = adb(*cmd)
        self.send(200, {"ok": ok and "Success" in out, "output": out})


if __name__ == "__main__":
    print(f"Pars AI USB bridge on http://127.0.0.1:{args.port}\nAllowed origins: {', '.join(sorted(ORIGINS))}\nTOKEN: {TOKEN}\n(Ctrl+C to stop)")
    try:
        http.server.ThreadingHTTPServer(("127.0.0.1", args.port), H).serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)
