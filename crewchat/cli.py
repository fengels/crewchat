"""crewchat command line (stdlib only).

  crewchat hub [--config crewchat.toml]        start the bridge
  crewchat send --as codex "@claude can you review TASK-12?"
  crewchat wait --as codex [--timeout 600]
  crewchat history [-n 20]
  crewchat init                                 write a crewchat.toml here

Exit codes of wait: 0 messages, 3 nothing new, 4 bridge unreachable for the whole timeout.
Short bridge restarts are retried by wait and send on their own.
The bridge URL comes from --url, $CREWCHAT_URL, or the port in crewchat.toml.
"""
import argparse
import http.client
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config as cfgmod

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
    """Repeats make_call(remaining_seconds) while the bridge is unreachable and time is left."""
    while True:
        try:
            return make_call(max(deadline - time.monotonic(), 0))
        except Unreachable:
            rest = deadline - time.monotonic()
            if rest <= 0:
                raise
            time.sleep(min(RETRY_PAUSE_SECONDS, rest))


def line(m):
    to = ",".join(m.get("to") or []) or "all"
    stamp = time.strftime("%H:%M:%S", time.localtime(m["ts"]))
    return f"#{m['id']} {stamp} {m['from']} -> {to}: {m['text']}"


def default_url():
    env = os.environ.get("CREWCHAT_URL")
    if env:
        return env.rstrip("/")
    try:
        return cfgmod.load().url
    except (OSError, ValueError, SystemExit):
        return f"http://127.0.0.1:{cfgmod.DEFAULT_PORT}"


def cmd_init(_args):
    target = pathlib.Path(cfgmod.FILE_NAME)
    if target.exists():
        print(f"{target} already exists", file=sys.stderr)
        return 1
    target.write_text(cfgmod.EXAMPLE, encoding="utf-8")
    print(f"wrote {target.resolve()}; add .crewchat/ to .gitignore")
    return 0


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "hub":
        from . import hub
        return hub.main(argv[1:])

    ap = argparse.ArgumentParser(prog="crewchat", description="Talk to a crewchat bridge.")
    ap.add_argument("--url", help="bridge URL (default: $CREWCHAT_URL or crewchat.toml)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("hub", help="start the bridge (see: crewchat hub --help)")
    s = sub.add_parser("send", help="post a message")
    s.add_argument("--as", dest="name", required=True)
    s.add_argument("text", nargs="+")
    w = sub.add_parser("wait", help="block until messages for you arrive")
    w.add_argument("--as", dest="name", required=True)
    w.add_argument("--timeout", type=float, default=600)
    h = sub.add_parser("history", help="print recent messages")
    h.add_argument("-n", type=int, default=20)
    sub.add_parser("init", help="write a crewchat.toml in the current folder")
    a = ap.parse_args(argv)
    if a.cmd == "init":
        return cmd_init(a)
    url = (a.url or default_url()).rstrip("/")

    try:
        if a.cmd == "send":
            body = {"from": a.name, "text": " ".join(a.text)}
            call_until(time.monotonic() + SEND_RETRY_SECONDS, lambda rest: call(f"{url}/send", body))
        elif a.cmd == "wait":
            name = urllib.parse.quote(a.name)
            msgs = call_until(time.monotonic() + a.timeout,
                              lambda rest: call(f"{url}/wait?as={name}&timeout={rest:.1f}",
                                                timeout=rest + HTTP_GRACE_SECONDS))
            for m in msgs:
                print(line(m))
            if not msgs:
                return EXIT_TIMEOUT
        else:
            for m in call(f"{url}/history?n={a.n}"):
                print(line(m))
    except Unreachable as e:
        print(f"crewchat bridge unreachable at {url}: {e}", file=sys.stderr)
        return EXIT_UNREACHABLE
    return 0


if __name__ == "__main__":
    sys.exit(main())
