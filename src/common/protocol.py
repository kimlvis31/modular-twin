"""Framed RPC shared by the controller and the standalone physics interpreter."""

import hashlib
import json
import re
import socket
import struct

MAX_FRAME = 16 << 20
VERSION = "mt.worker.v1"
FIELDS = {"protocol", "run_id", "worker_id", "step_id", "t0_ns", "t1_ns",
          "op", "schema_id", "payload"}
SCHEMA = {"ping":"mt.ping.v1","pong":"mt.pong.v1","render":"mt.render.v1","image":"mt.image.v1",
          "open": "mt.open.v1", "ready": "mt.ready.v1", "advance": "physics.advance.v1",
          "result": "physics.result.v1", "error": "mt.error.v1",
          **dict.fromkeys(("commit", "committed", "close", "closed"), "mt.empty.v1")}
REPLY = {"ping":"pong","render":"image","open": "ready", "advance": "result", "commit": "committed", "close": "closed"}


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def boundary(tick, hz):
    return tick * 1_000_000_000 // hz


def check(condition, message):
    if not condition:
        raise ValueError(message)


def validate(msg):
    check(isinstance(msg, dict) and set(msg) == FIELDS and msg["protocol"] == VERSION, "Envelope")
    op = msg["op"]
    check(op in SCHEMA and msg["schema_id"] == SCHEMA[op], "Operation or schema")
    for key in ("run_id", "worker_id"):
        check(isinstance(msg[key], str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,95}", msg[key]), key)
    times = [msg[k] for k in ("step_id", "t0_ns", "t1_ns")]
    if op in ("advance", "result", "commit", "committed") or (op == "error" and times[0] is not None):
        check(all(type(x) is int and 0 <= x < 2**63 for x in times) and times[1] < times[2], "Interval")
    else:
        check(times == [None] * 3, "Control times")
    data = msg["payload"]
    check(isinstance(data, dict), "Payload")
    if SCHEMA[op] == "mt.empty.v1":
        check(not data, "Empty payload required")
    return msg


def frame(run_id, worker_id, op, interval=(None, None, None), payload=None):
    k, a, b = interval
    return validate(dict(protocol=VERSION, run_id=run_id, worker_id=worker_id,
                         op=op, step_id=k, t0_ns=a, t1_ns=b,
                         schema_id=SCHEMA[op], payload={} if payload is None else payload))


def answer(msg, op, data=None):
    return frame(msg["run_id"], msg["worker_id"], op,
                 (msg["step_id"], msg["t0_ns"], msg["t1_ns"]), data)


def send(sock, msg):
    data = encode(validate(msg))
    check(len(data) <= MAX_FRAME, "Oversized frame")
    sock.sendall(struct.pack("!I", len(data)) + data)


def read_exact(sock, size):
    buf = bytearray()
    while len(buf) < size:
        try:
            chunk = sock.recv(size - len(buf))
        except TimeoutError as exc:
            if buf:
                raise ConnectionError("Incomplete frame") from exc
            raise
        if not chunk:
            raise ConnectionError("Peer disconnected")
        buf.extend(chunk)
    return bytes(buf)


def receive(sock):
    size, = struct.unpack("!I", read_exact(sock, 4))
    check(0 < size <= MAX_FRAME, "Invalid frame size")
    try:
        raw = read_exact(sock, size)
    except TimeoutError as exc:
        raise ConnectionError("Missing body") from exc
    msg = validate(json.loads(raw.decode("utf8"), object_pairs_hook=unique))
    encode(msg)  # Reject NaN and overflow.
    return msg


class Client:
    def __init__(self, sock, run_id, worker_id):
        self.sock, self.run_id, self.worker_id = sock, run_id, worker_id
        self.retries = 0
        self.previous = {}

    def call(self, op, interval=(None, None, None), payload=None):
        msg = frame(self.run_id, self.worker_id, op, interval, payload)
        expected = answer(msg, REPLY[op])
        for attempt in range(2 if op in ("advance", "commit") else 1):
            send(self.sock, msg)
            for _ in range(8):
                try:
                    reply = receive(self.sock)
                except socket.timeout:
                    self.retries += 1
                    break
                check(reply["run_id"] == self.run_id and reply["worker_id"] == self.worker_id, "Identity")
                if reply["op"] == "error":
                    raise RuntimeError(str(reply["payload"]))
                if all(reply[k] == expected[k] for k in FIELDS - {"payload"}):
                    self.previous[reply["op"]] = digest(reply)
                    return reply["payload"]
                check(self.previous.get(reply["op"]) == digest(reply), "Unexpected reply")
            else:
                raise ConnectionError("Too many duplicate responses")
        raise TimeoutError("Worker timeout")


def validate_commands(commands, names, k, t):
    check(type(commands) is list and len(commands)==len(names), "Incomplete control frame")
    for name,cmd in zip(sorted(names), commands):
        check(isinstance(cmd,dict) and set(cmd)=={"body","seq","effective_ns","brake"}
              and cmd["body"]==name and type(cmd["seq"]) is int and cmd["seq"]==k
              and type(cmd["effective_ns"]) is int and cmd["effective_ns"]==t
              and type(cmd["brake"]) is bool, "Invalid or stale vehicle command")


class Session:
    """Exactly one pending step. A lost session requires a fresh episode."""

    def __init__(self, factory):
        self.factory = factory
        self.engine = self.pending = self.last = None
        self.k = 0

    def handle(self, msg):
        op, data = msg["op"], msg["payload"]
        identity = (msg["run_id"], msg["worker_id"])
        if self.engine is None:
            check(op == "open", "Expected open")
            self.identity = identity
            self.n, self.hz = data["ticks_per_window"], data["physics_hz"]
            check(type(self.n) is int and type(self.hz) is int and 1 <= self.n <= 1000
                  and 1 <= self.hz <= 1000, "Invalid clock")
            self.engine = self.factory(data)
            self.k = data.get("config",{}).get("resume_step",0)
            check(type(self.k) is int and self.k>=0,"Resume step")
            return answer(msg, "ready", dict(manifest_id=data["manifest_id"], base_tick=self.engine.base))
        check(identity == self.identity, "Wrong session")
        if op == "ping":
            return answer(msg,"pong",dict(next=self.k,pending=self.pending is not None))
        if op == "render":
            check(self.pending is None and hasattr(self.engine,"render"),"Render session")
            return answer(msg,"image",self.engine.render(data))
        if op == "close":
            return answer(msg, "closed")
        if op == "commit" and msg == self.last:
            return answer(msg, "committed")
        check(msg["step_id"] == self.k and msg["t0_ns"] == boundary(self.k * self.n, self.hz)
              and msg["t1_ns"] == boundary((self.k + 1) * self.n, self.hz), "STEP_CONFLICT")
        if op == "advance":
            check(data.keys()=={"ticks","commands"} and type(data["ticks"]) is int
                  and data["ticks"]==self.n, "Bad command")
            interactive = getattr(self.engine,"drive",None) is not None
            if interactive:
                validate_commands(data["commands"],self.engine.drive.trucks,self.k,msg["t0_ns"])
            else:
                check(data["commands"]==[], "Bad command")
            if self.pending is None:
                value = (self.engine.advance(self.n,data["commands"]) if interactive
                         else self.engine.advance(self.n))
                self.pending = digest(msg), answer(msg, "result", value)
            check(self.pending[0] == digest(msg), "STEP_CONFLICT")
            return self.pending[1]
        check(op == "commit" and self.pending is not None, "No prepared step")
        self.last, self.pending = msg, None
        self.k += 1
        return answer(msg, "committed")


def serve(sock, factory):
    session = Session(factory)
    try:
        while True:
            msg = receive(sock)
            try:
                reply = session.handle(msg)
            except Exception as exc:
                send(sock, answer(msg, "error", {"code": "ENGINE_FAILED", "detail": type(exc).__name__}))
                raise
            send(sock, reply)
            if reply["op"] == "closed":
                return
    finally:
        if session.engine:
            session.engine.close()
