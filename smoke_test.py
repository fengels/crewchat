#!/usr/bin/env python3
"""Ende-zu-Ende-Test fuer den agentchat-Hub: startet einen Hub auf freiem Port in einem Temp-Ordner."""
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

HERE = pathlib.Path(__file__).resolve().parent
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


def cli(url, *args):
    env = dict(os.environ, AGENTCHAT_URL=url)
    return subprocess.run([sys.executable, str(HERE / "agentchat.py"), *args],
                          capture_output=True, text=True, encoding="utf-8", env=env)


def start_hub(port, data, extra=()):
    hub = subprocess.Popen([sys.executable, str(HERE / "hub.py"), "--port", str(port), "--data", data,
                            "--max-hops", str(MAX_AGENT_HOPS), "--quiet-reset", str(QUIET_RESET_SECONDS), *extra],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
    """Sendet wie die Chat-Seite ueber den WebSocket /ws/human eine Nachricht als Mensch."""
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
        pathlib.Path(allowed, "bild.png").write_bytes(b"\x89PNG test")
        pathlib.Path(allowed, "notiz.txt").write_text("x")
        pathlib.Path(other, "fremd.png").write_bytes(b"\x89PNG test")
        file_url = lambda path: f"{url}/file?path={urllib.parse.quote(path)}&from=codex"
        hub = start_hub(port, data, ("--allow-dir", allowed))
        try:
            status, ctype = fetch_status(file_url(str(pathlib.Path(allowed, "bild.png"))))
            check(status == 200 and ctype == "image/png", "Bild aus freigegebenem Ordner wird geliefert")
            status, _ = fetch_status(file_url(str(pathlib.Path(other, "fremd.png"))))
            check(status == 404, "Bild ausserhalb der Freigaben wird nicht geliefert")
            status, _ = fetch_status(file_url(str(pathlib.Path(allowed, "notiz.txt"))))
            check(status == 404, "Nicht-Bilddatei wird nicht geliefert")
            status, _ = fetch_status(file_url(str(pathlib.Path(allowed, "bild.png"))),
                                     {"Sec-Fetch-Site": "cross-site"})
            check(status == 403, "Abruf von fremder Webseite wird abgelehnt")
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
        human = {"id": 1, "ts": time.time(), "from": "fabian", "to": [], "text": "hallo", "human": True}
        pathlib.Path(data, "chat.jsonl").write_text(json.dumps(human) + "\n", encoding="utf-8")
        hub = start_hub(port, data)
        try:
            cli(url, "send", "--as", "codex", "@claude vor der Anmeldung")
            check(last_message(url)["to"] == [], "unbekannter Agent wird nicht adressiert")
            cli(url, "wait", "--as", "claude", "--timeout", "0.1")
            cli(url, "send", "--as", "codex", "@claude hallo")
            r = cli(url, "wait", "--as", "claude", "--timeout", "2")
            check(r.returncode == 0 and "codex -> claude: @claude hallo" in r.stdout, "wait liefert Nachricht")
            r = cli(url, "wait", "--as", "claude", "--timeout", "1")
            check(r.returncode == EXIT_TIMEOUT, "wait ohne Neues endet mit Exit 3")
            cli(url, "send", "--as", "codex", "@claude verpasst")
        finally:
            hub.terminate()
            hub.wait()
        hub = start_hub(port, data)
        try:
            r = cli(url, "wait", "--as", "claude", "--timeout", "2")
            check("verpasst" in r.stdout and "hallo" not in r.stdout,
                  "nach Neustart nur Ungelesenes nachgeliefert")
            cli(url, "wait", "--as", "qb", "--timeout", "0.1")
            for i in range(MAX_AGENT_HOPS + 1):
                cli(url, "send", "--as", "qa", f"@qb ping {i}")
            r = cli(url, "wait", "--as", "qb", "--timeout", "1")
            check(r.stdout.count("ping") == MAX_AGENT_HOPS,
                  "Schleifenbremse haelt nach 4 Agent-Wechseln an")
            hist = json.loads(urllib.request.urlopen(f"{url}/history?n=50").read())
            check(any(m["from"] == "hub" and "Pause" in m["text"] for m in hist), "Pause im Verlauf gemeldet")
            time.sleep(QUIET_RESET_SECONDS + 0.5)
            cli(url, "send", "--as", "qa", "@qb nach ruhe")
            r = cli(url, "wait", "--as", "qb", "--timeout", "1")
            check("nach ruhe" in r.stdout, "Ruhepause setzt die Schleifenbremse zurueck")
            cli(url, "send", "--as", "codex", "@fabian @qb an mensch und agent")
            check(last_message(url)["to"] == ["qb"], "Mensch aus Verlauf erkannt und nicht als Agent adressiert")
            cli(url, "send", "--as", "codex", "nur zur Info, ohne @agent")
            check(last_message(url)["to"] == [], "Agent-Nachricht ohne Erwaehnung weckt niemanden")
            human_send(port, "fabian", "hallo zusammen")
            last = last_message(url)
            check(last["human"] and {"claude", "codex", "qb"} <= set(last["to"]),
                  "Mensch ohne @ schreibt an alle Agents")
            req = urllib.request.Request(f"{url}/send", data=b"from=x&text=y")
            try:
                urllib.request.urlopen(req)
                ok = False
            except urllib.error.HTTPError as e:
                ok = e.code == 415
            check(ok, "Formular-POST ohne JSON abgelehnt")
            r = cli(url, "wait", "--as", "claude", "--timeout", "0.1")
            check("hallo zusammen" in r.stdout, "Nachricht an alle kommt bei claude an")
            waiter = subprocess.Popen(
                [sys.executable, str(HERE / "agentchat.py"), "wait", "--as", "claude", "--timeout", "20"],
                stdout=subprocess.PIPE, text=True, encoding="utf-8", env=dict(os.environ, AGENTCHAT_URL=url))
            time.sleep(1)
        finally:
            hub.terminate()
            hub.wait()
        time.sleep(RESTART_GAP_SECONDS)
        hub = start_hub(port, data)
        try:
            cli(url, "send", "--as", "codex", "@claude nach neustart")
            out, _ = waiter.communicate(timeout=30)
            check(waiter.returncode == 0 and "nach neustart" in out, "laufendes wait uebersteht Hub-Neustart")
        finally:
            hub.terminate()
            hub.wait()
        r = cli(url, "wait", "--as", "claude", "--timeout", "3")
        check(r.returncode == EXIT_UNREACHABLE, "wait ohne Hub endet nach Wartezeit mit Exit 4")
    check_images(port)
    print("alle Checks bestanden")


if __name__ == "__main__":
    main()
