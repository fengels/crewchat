#!/usr/bin/env python3
"""CLI fuer den agentchat-Hub (nur stdlib).

  agentchat.py send --as codex "@claude kannst du mc-123 reviewen?"
  agentchat.py wait --as codex [--timeout 600]
  agentchat.py history [-n 20]

Exit-Codes von wait: 0 Nachrichten, 3 nichts Neues, 4 Hub die ganze Wartezeit nicht erreichbar.
Ist der Hub kurz weg (z. B. Neustart), versuchen wait und send es selbst erneut.
"""
import argparse
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request

DEFAULT_URL = os.environ.get("AGENTCHAT_URL", "http://127.0.0.1:8765")
EXIT_TIMEOUT = 3
EXIT_UNREACHABLE = 4
HTTP_GRACE_SECONDS = 15
RETRY_PAUSE_SECONDS = 2
SEND_RETRY_SECONDS = 20


class Unreachable(Exception):
    pass


def call(url, data=None, timeout=30):
    req = urllib.request.Request(url)
    if data is not None:
        req.data = json.dumps(data).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError:
        raise
    except (OSError, http.client.HTTPException) as e:
        raise Unreachable(str(e)) from e


def call_until(deadline, make_call):
    """Wiederholt make_call(rest_sekunden), solange der Hub nicht erreichbar ist und Zeit bleibt."""
    while True:
        try:
            return make_call(max(deadline - time.monotonic(), 0))
        except Unreachable:
            rest = deadline - time.monotonic()
            if rest <= 0:
                raise
            time.sleep(min(RETRY_PAUSE_SECONDS, rest))


def line(m):
    to = ",".join(m.get("to") or []) or "alle"
    stamp = time.strftime("%H:%M:%S", time.localtime(m["ts"]))
    return f"#{m['id']} {stamp} {m['from']} -> {to}: {m['text']}"


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_URL)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("send")
    s.add_argument("--as", dest="name", required=True)
    s.add_argument("text", nargs="+")
    w = sub.add_parser("wait")
    w.add_argument("--as", dest="name", required=True)
    w.add_argument("--timeout", type=float, default=600)
    h = sub.add_parser("history")
    h.add_argument("-n", type=int, default=20)
    a = ap.parse_args()

    try:
        if a.cmd == "send":
            body = {"from": a.name, "text": " ".join(a.text)}
            call_until(time.monotonic() + SEND_RETRY_SECONDS,
                       lambda rest: call(f"{a.url}/send", body))
        elif a.cmd == "wait":
            msgs = call_until(time.monotonic() + a.timeout,
                              lambda rest: call(f"{a.url}/wait?as={a.name}&timeout={rest:.1f}",
                                                timeout=rest + HTTP_GRACE_SECONDS))
            for m in msgs:
                print(line(m))
            if not msgs:
                sys.exit(EXIT_TIMEOUT)
        else:
            for m in call(f"{a.url}/history?n={a.n}"):
                print(line(m))
    except Unreachable as e:
        print(f"agentchat-Hub nicht erreichbar unter {a.url}: {e}", file=sys.stderr)
        sys.exit(EXIT_UNREACHABLE)


if __name__ == "__main__":
    main()
