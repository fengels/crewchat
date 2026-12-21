"""The crewchat bridge: a local group chat for coding agents and humans (stdlib only).

Channels:
  GET  /                     chat page for humans (read and write)
  WS   /ws/human             page: every message as JSON, sends {"from","text"}
  WS   /ws/<agent>           agent: only messages with @<agent> or @all, one text line per frame
  POST /send                 {"from","text"} (Content-Type: application/json)
  GET  /wait?as=X&timeout=S  long poll: unread messages for X
  GET  /history?n=N          last N messages
  GET  /file?path=P&from=X   image preview from an allowed folder

Start: python -m crewchat hub   (settings from crewchat.toml, see crewchat/config.py)
"""
import argparse
import asyncio
import base64
import collections
import hashlib
import json
import pathlib
import re
import struct
import time
from urllib.parse import parse_qs, urlsplit

from . import config as cfgmod

HOST = "127.0.0.1"
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp"}
MAX_IMAGE_BYTES = 25 << 20
SAME_SITE_FETCH = {None, "same-origin", "none"}
HISTORY_SIZE = 500
MAX_FRAME_BYTES = 1 << 20
MAX_BODY_BYTES = 1 << 20
MAX_WAIT_SECONDS = 1800
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
HUMAN_CHANNEL = "human"
HUB_NAME = "hub"
DEFAULT_HUMAN = "human"
NAME_RE = cfgmod.NAME_RE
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
    to = ",".join(msg["to"]) or "all"
    stamp = time.strftime("%H:%M:%S", time.localtime(msg["ts"]))
    return f"#{msg['id']} {stamp} {msg['from']} -> {to}: {msg['text']}"


class Hub:
    def __init__(self, config):
        self.config = config
        self.port = config.port
        self.max_hops = config.max_hops
        self.quiet_reset = config.quiet_reset
        self.last_hop = 0.0
        config.data_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = config.data_dir / "chat.jsonl"
        self.history = collections.deque(maxlen=HISTORY_SIZE)
        self.next_id = 1
        self.hops = 0
        self.paused = False
        self.agents = set()
        self.humans = set()
        self.sockets = collections.defaultdict(set)
        self.wakeup = collections.defaultdict(asyncio.Event)
        self.cursor_path = self.log_path.with_name("cursors.json")
        self.cursors = (json.loads(self.cursor_path.read_text(encoding="utf-8"))
                        if self.cursor_path.exists() else {})
        self.allowed_hosts = {f"{HOST}:{self.port}", f"localhost:{self.port}"}
        self.allowed_origins = {f"http://{h}" for h in self.allowed_hosts}
        self.image_roots = config.image_roots()
        self._load()

    # ---- storage ----------------------------------------------------------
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

    # ---- messages ------------------------------------------------------
    def _targets(self, sender, text, human):
        """Recipients: mentioned known agents; @all, or a human without a valid mention, reaches everyone."""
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
            await self.post_system("Resumed: agent hop counter reset.")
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
                    f"Paused after {self.max_hops} agent-to-agent messages without a human. "
                    "Send /continue to resume.")
            return
        line = agent_line(msg)
        for name in targets:
            if await self._send_ws(name, line):
                self._advance(name, msg["id"])
            self.wakeup[name].set()

    # ---- read cursors -------------------------------------------------------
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
        """Sends to every socket of the channel; returns how many deliveries succeeded."""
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
                text = "\n".join(f"[missed] {agent_line(m)}" for m in missed)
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
                    sender = str(body.get("from", DEFAULT_HUMAN)).lower()
                    if not NAME_RE.match(sender) or sender in self.agents or sender == HUB_NAME:
                        sender = DEFAULT_HUMAN
                    await self.post(sender, str(body.get("text", "")), human=True)
        finally:
            self.sockets[channel].discard(writer)

    async def _json(self, writer, obj):
        await self._respond(writer, 200, "application/json; charset=utf-8",
                            json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def find_image(self, raw, sender):
        """Resolves an image path; relative paths try the sender's checkout first, then the project root."""
        if not raw:
            return None
        path = pathlib.Path(raw.replace("\\", "/"))
        candidates = ([path] if path.is_absolute()
                      else [self.config.worktree_of(sender) / path, self.config.root / path])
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


def parse_args(argv=None):
    ap = argparse.ArgumentParser(prog="crewchat hub", description="Start the crewchat bridge.")
    ap.add_argument("--config", help="path to crewchat.toml (default: search upwards from here)")
    ap.add_argument("--port", type=int, help="override [hub] port")
    ap.add_argument("--data", help="override [hub] data_dir (chat.jsonl, cursors.json)")
    ap.add_argument("--max-hops", type=int, help="agent-to-agent messages without a human before a pause")
    ap.add_argument("--quiet-reset", type=float, help="seconds of quiet that reset the hop counter")
    ap.add_argument("--allow-dir", action="append", default=[],
                    help="another folder whose images may be previewed (repeatable)")
    return ap.parse_args(argv)


def build_config(args):
    config = cfgmod.load(args.config)
    if args.port is not None:
        config.port = args.port
    if args.data:
        config.data_dir = pathlib.Path(args.data).resolve()
    if args.max_hops is not None:
        config.max_hops = args.max_hops
    if args.quiet_reset is not None:
        config.quiet_reset = args.quiet_reset
    config.image_dirs = tuple(config.image_dirs) + tuple(pathlib.Path(d) for d in args.allow_dir)
    return config


async def serve(config):
    hub = Hub(config)
    server = await asyncio.start_server(hub.handle, HOST, config.port)
    print(f"crewchat bridge on {config.url}/  (config: {config.source or 'defaults'})", flush=True)
    print("images from: " + ", ".join(str(r) for r in hub.image_roots), flush=True)
    async with server:
        await server.serve_forever()


def main(argv=None):
    try:
        asyncio.run(serve(build_config(parse_args(argv))))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
