#!/usr/bin/env python3
"""End-to-end test of the crewchat bridge: starts bridges on a free port in temp folders."""
import base64
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HOME = pathlib.Path(__file__).resolve().parents[1]
EXIT_TIMEOUT = 3
EXIT_UNREACHABLE = 4
RESTART_GAP_SECONDS = 3
STARTUP_SECONDS = 10
MAX_AGENT_HOPS = 4
QUIET_RESET_SECONDS = 3


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def env_for(url=None):
    env = dict(os.environ, PYTHONPATH=str(HOME))
    env.pop("CREWCHAT_CONFIG", None)
    if url:
        env["CREWCHAT_URL"] = url
    return env


def cli(url, *args):
    return subprocess.run([sys.executable, "-m", "crewchat", *args], cwd=tempfile.gettempdir(),
                          capture_output=True, text=True, encoding="utf-8", env=env_for(url))


def start_hub(port, data, extra=()):
    hub = subprocess.Popen([sys.executable, "-m", "crewchat", "hub", "--port", str(port), "--data", data,
                            "--max-hops", str(MAX_AGENT_HOPS), "--quiet-reset", str(QUIET_RESET_SECONDS), *extra],
                           cwd=data, env=env_for(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + STARTUP_SECONDS
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/history?n=1", timeout=1)
            return hub
        except OSError:
            time.sleep(0.1)
    hub.kill()
    raise SystemExit("hub did not start")


def human_send(port, name, text):
    """Sends a message as a human over /ws/human, like the chat page does."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f"GET /ws/human HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                      f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                      "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += sock.recv(1024)
        payload = json.dumps({"from": name, "text": text}).encode()
        mask = os.urandom(4)
        assert len(payload) < 126
        sock.sendall(bytes([0x81, 0x80 | len(payload)]) + mask
                     + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        time.sleep(0.5)


def last_message(url):
    return json.loads(urllib.request.urlopen(f"{url}/history?n=1").read())[-1]


def fetch_status(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.headers.get("Content-Type")
    except urllib.error.HTTPError as e:
        return e.code, None


def check_images(port):
    url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory() as data, tempfile.TemporaryDirectory() as allowed, \
            tempfile.TemporaryDirectory() as other:
        pathlib.Path(allowed, "pic.png").write_bytes(b"\x89PNG test")
        pathlib.Path(allowed, "note.txt").write_text("x")
        pathlib.Path(other, "other.png").write_bytes(b"\x89PNG test")
        file_url = lambda path: f"{url}/file?path={urllib.parse.quote(path)}&from=codex"
        hub = start_hub(port, data, ("--allow-dir", allowed))
        try:
            status, ctype = fetch_status(file_url(str(pathlib.Path(allowed, "pic.png"))))
            check(status == 200 and ctype == "image/png", "image from an allowed folder is served")
            status, _ = fetch_status(file_url(str(pathlib.Path(other, "other.png"))))
            check(status == 404, "image outside the allowed folders is refused")
            status, _ = fetch_status(file_url(str(pathlib.Path(allowed, "note.txt"))))
            check(status == 404, "non-image file is refused")
            status, _ = fetch_status(file_url(str(pathlib.Path(allowed, "pic.png"))),
                                     {"Sec-Fetch-Site": "cross-site"})
            check(status == 403, "cross-site fetch is refused")
        finally:
            hub.terminate()
            hub.wait()


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        raise SystemExit(1)


def main():
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory() as data:
        human = {"id": 1, "ts": time.time(), "from": "kirk", "to": [], "text": "hello", "human": True}
        pathlib.Path(data, "chat.jsonl").write_text(json.dumps(human) + "\n", encoding="utf-8")
        hub = start_hub(port, data)
        try:
            cli(url, "send", "--as", "codex", "@claude before joining")
            check(last_message(url)["to"] == [], "unknown agent is not addressed")
            cli(url, "wait", "--as", "claude", "--timeout", "0.1")
            cli(url, "send", "--as", "codex", "@claude hello")
            r = cli(url, "wait", "--as", "claude", "--timeout", "2")
            check(r.returncode == 0 and "codex -> claude: @claude hello" in r.stdout, "wait returns the message")
            r = cli(url, "wait", "--as", "claude", "--timeout", "1")
            check(r.returncode == EXIT_TIMEOUT, "wait without news exits with 3")
            cli(url, "send", "--as", "codex", "@claude missed")
        finally:
            hub.terminate()
            hub.wait()
        hub = start_hub(port, data)
        try:
            r = cli(url, "wait", "--as", "claude", "--timeout", "2")
            check("missed" in r.stdout and "hello" not in r.stdout,
                  "after a restart only unread messages are delivered")
            cli(url, "wait", "--as", "qb", "--timeout", "0.1")
            for i in range(MAX_AGENT_HOPS + 1):
                cli(url, "send", "--as", "qa", f"@qb ping {i}")
            r = cli(url, "wait", "--as", "qb", "--timeout", "1")
            check(r.stdout.count("ping") == MAX_AGENT_HOPS,
                  "loop brake holds after 4 agent hops")
            hist = json.loads(urllib.request.urlopen(f"{url}/history?n=50").read())
            check(any(m["from"] == "hub" and "Paused" in m["text"] for m in hist), "pause is announced in the history")
            time.sleep(QUIET_RESET_SECONDS + 0.5)
            cli(url, "send", "--as", "qa", "@qb after quiet")
            r = cli(url, "wait", "--as", "qb", "--timeout", "1")
            check("after quiet" in r.stdout, "quiet time resets the loop brake")
            cli(url, "send", "--as", "codex", "@kirk @qb to human and agent")
            check(last_message(url)["to"] == ["qb"], "human from the history is not addressed as an agent")
            cli(url, "send", "--as", "codex", "just fyi, no @agent")
            check(last_message(url)["to"] == [], "agent message without mention wakes nobody")
            human_send(port, "kirk", "hello everyone")
            last = last_message(url)
            check(last["human"] and {"claude", "codex", "qb"} <= set(last["to"]),
                  "human without @ reaches all agents")
            req = urllib.request.Request(f"{url}/send", data=b"from=x&text=y")
            try:
                urllib.request.urlopen(req)
                ok = False
            except urllib.error.HTTPError as e:
                ok = e.code == 415
            check(ok, "form POST without JSON is refused")
            r = cli(url, "wait", "--as", "claude", "--timeout", "0.1")
            check("hello everyone" in r.stdout, "message to everyone reaches claude")
            waiter = subprocess.Popen(
                [sys.executable, "-m", "crewchat", "wait", "--as", "claude", "--timeout", "20"],
                stdout=subprocess.PIPE, text=True, encoding="utf-8", env=env_for(url))
            time.sleep(1)
        finally:
            hub.terminate()
            hub.wait()
        time.sleep(RESTART_GAP_SECONDS)
        hub = start_hub(port, data)
        try:
            cli(url, "send", "--as", "codex", "@claude after restart")
            out, _ = waiter.communicate(timeout=30)
            check(waiter.returncode == 0 and "after restart" in out, "running wait survives a bridge restart")
        finally:
            hub.terminate()
            hub.wait()
        r = cli(url, "wait", "--as", "claude", "--timeout", "3")
        check(r.returncode == EXIT_UNREACHABLE, "wait without bridge exits with 4 after the timeout")
    check_images(port)
    print("all checks passed")


if __name__ == "__main__":
    main()
