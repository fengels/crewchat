#!/usr/bin/env python3
"""Lokaler Gruppen-Chat-Hub fuer Agents und Menschen (nur stdlib).

Kanaele:
  GET  /                 Chat-Seite zum Mitlesen und Schreiben
  WS   /ws/human         Seite: alle Nachrichten als JSON, sendet {"from","text"}
  WS   /ws/<agent>       Agent: nur Nachrichten mit @<agent> oder @all, je Frame eine Textzeile
  POST /send             {"from","text"} (Content-Type: application/json)
  GET  /wait?as=X&timeout=S   Long-Poll: ungelesene Nachrichten fuer X
  GET  /history?n=N      letzte N Nachrichten

Start im Hauptordner: python tools/agentchat/hub.py   (Daten unter logs/agentchat/)
"""
import argparse
import asyncio
import base64
import collections
import hashlib
import json
import os
import pathlib
import re
import struct
import time
from urllib.parse import parse_qs, urlsplit

HOST = "127.0.0.1"
DEFAULT_PORT = 8765
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = REPO_ROOT / "logs" / "agentchat"
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp"}
MAX_IMAGE_BYTES = 25 << 20
SAME_SITE_FETCH = {None, "same-origin", "none"}
DEFAULT_MAX_HOPS = 12
DEFAULT_QUIET_RESET_SECONDS = 300
HISTORY_SIZE = 500
MAX_FRAME_BYTES = 1 << 20
MAX_BODY_BYTES = 1 << 20
MAX_WAIT_SECONDS = 1800
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
HUMAN_CHANNEL = "human"
HUB_NAME = "hub"
NAME_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
MENTION_RE = re.compile(r"@([A-Za-z0-9_-]+)")
OP_TEXT, OP_CLOSE, OP_PING, OP_PONG = 0x1, 0x8, 0x9, 0xA

PAGE_PATH = pathlib.Path(__file__).with_name("page.html")


def ws_frame(opcode, payload):
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + struct.pack(">H", n)
    else:
        head += bytes([127]) + struct.pack(">Q", n)
    return head + payload


async def ws_read(reader):
    b1, b2 = await reader.readexactly(2)
    opcode, masked, n = b1 & 0x0F, b2 & 0x80, b2 & 0x7F
    if n == 126:
        n = struct.unpack(">H", await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", await reader.readexactly(8))[0]
    if n > MAX_FRAME_BYTES:
        raise ValueError("frame too large")
    mask = await reader.readexactly(4) if masked else b""
    data = await reader.readexactly(n)
    if masked:
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return opcode, data


def agent_line(msg):
    to = ",".join(msg["to"]) or "alle"
    stamp = time.strftime("%H:%M:%S", time.localtime(msg["ts"]))
    return f"#{msg['id']} {stamp} {msg['from']} -> {to}: {msg['text']}"


def default_image_roots():
    """Hauptordner, Agent-Worktrees daneben (MathCrawler-*) und die lokalen Exporte."""
    roots = [REPO_ROOT, *sorted(REPO_ROOT.parent.glob(REPO_ROOT.name + "-*"))]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(pathlib.Path(local) / "MathCrawler" / "exports")
    return roots


def resolve_dirs(paths):
    dirs = []
    for p in paths:
        try:
            r = pathlib.Path(p).resolve(strict=True)
        except OSError:
            continue
        if r.is_dir():
            dirs.append(r)
    return dirs


def worktree_of(name):
    """Worktree eines Agents (MathCrawler-<name>), sonst der Hauptordner."""
    w = REPO_ROOT.parent / f"{REPO_ROOT.name}-{name}"
    return w if NAME_RE.match(name or "") and w.is_dir() else REPO_ROOT


class Hub:
    def __init__(self, port, log_path, max_hops=DEFAULT_MAX_HOPS,
                 quiet_reset=DEFAULT_QUIET_RESET_SECONDS):
        self.port = port
        self.max_hops = max_hops
        self.quiet_reset = quiet_reset
        self.last_hop = 0.0
        self.log_path = log_path
        self.history = collections.deque(maxlen=HISTORY_SIZE)
        self.next_id = 1
        self.hops = 0
        self.paused = False
        self.agents = set()
        self.humans = set()
        self.sockets = collections.defaultdict(set)
        self.wakeup = collections.defaultdict(asyncio.Event)
        self.cursor_path = log_path.with_name("cursors.json")
        self.cursors = (json.loads(self.cursor_path.read_text(encoding="utf-8"))
                        if self.cursor_path.exists() else {})
        self.allowed_hosts = {f"{HOST}:{port}", f"localhost:{port}"}
        self.allowed_origins = {f"http://{h}" for h in self.allowed_hosts}
        self.image_roots = []
        self._load()

    # ---- Speicher ---------------------------------------------------------
    def _load(self):
        if not self.log_path.exists():
            return
        for line in self.log_path.read_text(encoding="utf-8").splitlines():
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            self.history.append(msg)
            self.next_id = max(self.next_id, msg["id"] + 1)
            if msg.get("human"):
                self.humans.add(msg["from"])
            elif msg["from"] != HUB_NAME:
                self.agents.add(msg["from"])
        self.agents |= set(self.cursors) - self.humans
        self.agents -= self.humans

    def _store(self, msg):
        self.history.append(msg)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")

    # ---- Nachrichten ------------------------------------------------------
    def _targets(self, sender, text, human):
        """Empfaenger: erwaehnte bekannte Agents; @all oder Mensch ohne gueltige Erwaehnung an alle."""
        names = {m.lower() for m in MENTION_RE.findall(text)}
        known = self.agents - self.humans - {sender, HUMAN_CHANNEL, HUB_NAME}
        if "all" in names:
            return sorted(known)
        targets = names & known
        if human and not targets:
            targets = known
        return sorted(targets)

    async def post(self, sender, text, human):
        text = text.strip()
        if not text:
            return
        if human and text == "/continue":
            self.hops, self.paused = 0, False
            await self.post_system("Weiter: Agent-Wechsel zurueckgesetzt.")
            return
        (self.humans if human else self.agents).add(sender)
        targets = self._targets(sender, text, human)
        if human:
            self.hops, self.paused = 0, False
        elif targets:
            now = time.time()
            if now - self.last_hop > self.quiet_reset:
                self.hops, self.paused = 0, False
            self.last_hop = now
            self.hops += 1
        held = not human and bool(targets) and self.hops > self.max_hops
        msg = {"id": self.next_id, "ts": time.time(), "from": sender,
               "to": targets, "text": text, "human": human}
        if held:
            msg["held"] = True
        self.next_id += 1
        self._store(msg)
        await self._send_ws(HUMAN_CHANNEL, json.dumps(msg, ensure_ascii=False))
        if held:
            if not self.paused:
                self.paused = True
                await self.post_system(
                    f"Pause nach {self.max_hops} Agent-Wechseln ohne Mensch. "
                    "Mit /continue freigeben.")
            return
        line = agent_line(msg)
        for name in targets:
            if await self._send_ws(name, line):
                self._advance(name, msg["id"])
            self.wakeup[name].set()

    # ---- Lesezeiger -------------------------------------------------------
    def _unread(self, name):
        cursor = self.cursors.get(name, 0)
        return [m for m in self.history
                if m["id"] > cursor and name in m["to"] and not m.get("held")]

    def _advance(self, name, msg_id):
        if msg_id > self.cursors.get(name, 0):
            self.cursors[name] = msg_id
            self.cursor_path.write_text(json.dumps(self.cursors), encoding="utf-8")

    async def post_system(self, text):
        msg = {"id": self.next_id, "ts": time.time(), "from": HUB_NAME,
               "to": [], "text": text, "human": False}
        self.next_id += 1
        self._store(msg)
        await self._send_ws(HUMAN_CHANNEL, json.dumps(msg, ensure_ascii=False))

    async def _send_ws(self, channel, text):
        """Sendet an alle Sockets des Kanals; liefert die Zahl erfolgreicher Zustellungen."""
        delivered, dead = 0, []
        for w in list(self.sockets[channel]):
            try:
                w.write(ws_frame(OP_TEXT, text.encode("utf-8")))
                await w.drain()
                delivered += 1
            except (ConnectionError, RuntimeError):
                dead.append(w)
        for w in dead:
            self.sockets[channel].discard(w)
        return delivered

    async def wait(self, name, timeout):
        self.agents.add(name)
        msgs = self._unread(name)
        if not msgs:
            event = self.wakeup[name]
            event.clear()
            try:
                await asyncio.wait_for(event.wait(), timeout)
            except asyncio.TimeoutError:
                return []
            msgs = self._unread(name)
        if msgs:
            self._advance(name, msgs[-1]["id"])
        return msgs

    # ---- HTTP / WebSocket -------------------------------------------------
    async def handle(self, reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            headers = {}
            for l in lines[1:]:
                if ":" in l:
                    k, v = l.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            if headers.get("host") not in self.allowed_hosts:
                return await self._respond(writer, 403, "text/plain", b"bad host")
            origin = headers.get("origin")
            if origin is not None and origin not in self.allowed_origins:
                return await self._respond(writer, 403, "text/plain", b"bad origin")
            url = urlsplit(target)
            q = parse_qs(url.query)
            if headers.get("upgrade", "").lower() == "websocket" and url.path.startswith("/ws/"):
                await self._websocket(reader, writer, url.path[4:], headers)
            elif method == "GET" and url.path == "/":
                await self._respond(writer, 200, "text/html; charset=utf-8", PAGE_PATH.read_bytes())
            elif method == "POST" and url.path == "/send":
                await self._http_send(reader, writer, headers)
            elif method == "GET" and url.path == "/wait":
                name = q.get("as", [""])[0].lower()
                if not NAME_RE.match(name) or name == HUMAN_CHANNEL:
                    return await self._respond(writer, 400, "text/plain", b"bad name")
                timeout = min(float(q.get("timeout", ["600"])[0]), MAX_WAIT_SECONDS)
                msgs = await self.wait(name, timeout)
                await self._json(writer, msgs)
            elif method == "GET" and url.path == "/file":
                if headers.get("sec-fetch-site") not in SAME_SITE_FETCH:
                    return await self._respond(writer, 403, "text/plain", b"cross-site")
                image = self.find_image(q.get("path", [""])[0], q.get("from", [""])[0].lower())
                if image is None:
                    return await self._respond(writer, 404, "text/plain", b"not found")
                await self._respond(writer, 200, IMAGE_TYPES[image.suffix.lower()], image.read_bytes())
            elif method == "GET" and url.path == "/history":
                n = int(q.get("n", ["20"])[0])
                await self._json(writer, list(self.history)[-n:])
            else:
                await self._respond(writer, 404, "text/plain", b"not found")
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _http_send(self, reader, writer, headers):
        if not headers.get("content-type", "").startswith("application/json"):
            return await self._respond(writer, 415, "text/plain", b"json only")
        length = int(headers.get("content-length", "0"))
        if length > MAX_BODY_BYTES:
            return await self._respond(writer, 413, "text/plain", b"too large")
        body = json.loads(await reader.readexactly(length))
        sender = str(body.get("from", "")).lower()
        if not NAME_RE.match(sender) or sender in (HUMAN_CHANNEL, HUB_NAME):
            return await self._respond(writer, 400, "text/plain", b"bad name")
        await self.post(sender, str(body.get("text", "")), human=False)
        await self._json(writer, {"ok": True})

    async def _websocket(self, reader, writer, channel, headers):
        channel = channel.lower()
        if not NAME_RE.match(channel) or channel == HUB_NAME:
            return await self._respond(writer, 400, "text/plain", b"bad channel")
        key = headers.get("sec-websocket-key", "")
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        writer.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                      f"Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        await writer.drain()
        if channel == HUMAN_CHANNEL:
            for msg in self.history:
                writer.write(ws_frame(OP_TEXT, json.dumps(msg, ensure_ascii=False).encode("utf-8")))
            await writer.drain()
        else:
            self.agents.add(channel)
            missed = self._unread(channel)
            if missed:
                text = "\n".join(f"[nachgeholt] {agent_line(m)}" for m in missed)
                writer.write(ws_frame(OP_TEXT, text.encode("utf-8")))
                await writer.drain()
                self._advance(channel, missed[-1]["id"])
        self.sockets[channel].add(writer)
        try:
            while True:
                opcode, data = await ws_read(reader)
                if opcode == OP_CLOSE:
                    writer.write(ws_frame(OP_CLOSE, b""))
                    await writer.drain()
                    break
                if opcode == OP_PING:
                    writer.write(ws_frame(OP_PONG, data))
                    await writer.drain()
                elif opcode == OP_TEXT and channel == HUMAN_CHANNEL:
                    body = json.loads(data)
                    sender = str(body.get("from", "mensch")).lower()
                    if not NAME_RE.match(sender) or sender in self.agents or sender == HUB_NAME:
                        sender = "mensch"
                    await self.post(sender, str(body.get("text", "")), human=True)
        finally:
            self.sockets[channel].discard(writer)

    async def _json(self, writer, obj):
        await self._respond(writer, 200, "application/json; charset=utf-8",
                            json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def find_image(self, raw, sender):
        """Loest einen Bildpfad auf; relativ zuerst im Worktree des Absenders, dann im Hauptordner."""
        if not raw:
            return None
        path = pathlib.Path(raw.replace("\\", "/"))
        candidates = [path] if path.is_absolute() else [worktree_of(sender) / path, REPO_ROOT / path]
        for candidate in candidates:
            try:
                resolved = candidate.resolve(strict=True)
                if (resolved.suffix.lower() in IMAGE_TYPES and resolved.is_file()
                        and any(resolved.is_relative_to(root) for root in self.image_roots)
                        and resolved.stat().st_size <= MAX_IMAGE_BYTES):
                    return resolved
            except OSError:
                continue
        return None

    async def _respond(self, writer, status, ctype, body):
        writer.write((f"HTTP/1.1 {status} X\r\nContent-Type: {ctype}\r\n"
                      f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                      "Connection: close\r\n\r\n").encode() + body)
        await writer.drain()


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--max-hops", type=int, default=DEFAULT_MAX_HOPS,
                    help="Agent-zu-Agent-Nachrichten ohne Mensch bis zur Pause")
    ap.add_argument("--quiet-reset", type=float, default=DEFAULT_QUIET_RESET_SECONDS,
                    help="Sekunden ohne Agent-Wechsel, nach denen der Zaehler auf 0 faellt")
    ap.add_argument("--allow-dir", action="append", default=[],
                    help="weiterer Ordner, aus dem Bilder angezeigt werden duerfen (mehrfach)")
    ap.add_argument("--data", default=str(DEFAULT_DATA_DIR),
                    help="Ordner fuer chat.jsonl und cursors.json")
    args = ap.parse_args()
    data_dir = pathlib.Path(args.data)
    data_dir.mkdir(parents=True, exist_ok=True)
    hub = Hub(args.port, data_dir / "chat.jsonl", args.max_hops, args.quiet_reset)
    server = await asyncio.start_server(hub.handle, HOST, args.port)
    hub.image_roots = resolve_dirs(default_image_roots() + args.allow_dir)
    print(f"agentchat hub on http://{HOST}:{args.port}/", flush=True)
    print("Bilder aus: " + ", ".join(str(r) for r in hub.image_roots), flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
