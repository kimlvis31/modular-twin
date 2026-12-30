"""One forklift / one worker profile. Domain rules stay outside twin_core."""

from math import isfinite
from physics_worker import FRAME, MOUNTS
from twin_core import Signature, compile_graph
from twin_wire import check

POSE = "world.poses.v1"
OBS = "uwb.observations.v1"
STATE = "tracking.states.v1"
RISK = "safety.pair_risks.v1"
RESOURCE = "uwb.resources.v1"
REQUEST = "uwb.sensing_requests.v1"
GRANT = "uwb.grants.v1"
SERVICES = {
    "physics": Signature("advance", {}, {"poses": POSE}, "worker"),
    "allocator": Signature("decide", {"requests": REQUEST}, {"grants": GRANT}),
    "uwb": Signature("advance", {"grants": GRANT, "poses": POSE},
                     {"observations": OBS, "resources": RESOURCE}),
    "evaluation": Signature("observe", {"poses": POSE, "states": STATE, "risks": RISK, "grants": GRANT}, {}),
}


def fields(row, keys):
    check(isinstance(row, dict) and set(row) == set(keys.split()), f"Expected {keys}")
    for key, value in row.items():
        if key.endswith("_ns"):
            check(type(value) is int and 0 <= value < 2**63, key)
        if key.endswith("_id"):
            check(isinstance(value, str) and value, key)
    for key in ("pair", "body_pair"):
        if key in row:
            pair = row[key]
            check(isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1]
                  and all(isinstance(x, str) and x for x in pair), "Invalid pair")
    for key in ("p_m", "q_wxyz", "v_mps"):
        if row.get(key) is not None:
            check(len(row[key]) == (4 if key == "q_wxyz" else 3)
                  and all(isfinite(x) for x in row[key]), key)


def batch(keys, predicate=lambda r: True):
    def validate(rows):
        check(isinstance(rows, list), "Expected list")
        for r in rows:
            fields(r, keys)
            check(predicate(r), "Invalid record")
    return validate


def resources(r):
    fields(r, "as_of_ns remaining_slots")
    check(type(r["remaining_slots"]) is int and r["remaining_slots"] >= 0, "Capacity")


SCHEMAS = {
    RESOURCE: ("latest", resources),
    POSE: ("now", batch("tick time_ns body_id p_m q_wxyz")),
    OBS: ("inbox", batch("obs_id exchange_id pair measured_ns completed_ns available_ns status range_m",
                         lambda r: r["measured_ns"] <= r["completed_ns"] <= r["available_ns"]
                         and ((r["status"] == "ok" and isfinite(r["range_m"]) and r["range_m"] >= 0)
                              or (r["status"] == "timeout" and r["range_m"] is None)))),
    STATE: ("now", batch("estimate_id object_id basis_ns produced_ns frame_id valid p_m v_mps",
                         lambda r: r["basis_ns"] <= r["produced_ns"] and type(r["valid"]) is bool
                         and r["valid"] == (r["p_m"] is not None))),
    RISK: ("now", batch("risk_id body_pair estimate_ids evaluated_ns valid_until_ns level",
                        lambda r: r["level"] in ("unknown", "high", "medium", "low")
                        and r["valid_until_ns"] >= r["evaluated_ns"])),
    REQUEST: ("now", batch("request_id pair issued_ns earliest_ns deadline_ns priority",
                           lambda r: r["issued_ns"] <= r["earliest_ns"] < r["deadline_ns"]
                           and type(r["priority"]) is int)),
    GRANT: ("now", batch("grant_id request_id pair effective_ns start_ns expires_ns",
                         lambda r: r["effective_ns"] <= r["start_ns"] < r["expires_ns"])),
}


def compile_profile(cfg):
    profile = cfg["profile"]
    check(cfg["frame"] == FRAME and profile["scene_id"] == "crossing", "Frame or scene")
    check(profile["slots_per_window"] == profile["request_lead_windows"] == 1, "Slot profile")
    check(1 <= cfg["clock"]["physics_hz"] <= 1000 and cfg["clock"]["ticks_per_window"] <= 1000
          and cfg["clock"]["ticks_per_window"] * 10**9 >= cfg["clock"]["physics_hz"] * 14000000,
          "Window must fit a 14 ms slot plan")
    check(cfg["nodes"]["policy"]["config"]["policy"] in ("fixed", "adaptive"), "Policy")
    check(profile["radios"] == {"rf": {"body_id":"forklift", "mount_id":"front"},
                                 "rw": {"body_id":"worker", "mount_id":"tag"}}, "Mounts")
    initial = cfg["initial"]["allocate.grants"]
    SCHEMAS[GRANT][1](initial)
    check(len(initial) == 1 and initial[0]["pair"] == ["rf", "rw"] and
          initial[0]["start_ns"] == 4000000 and initial[0]["expires_ns"] == 14000000, "Bootstrap")
    plan = compile_graph(cfg, SERVICES, SCHEMAS, {POSE})
    check({name: node.get("service") for name, node in cfg["nodes"].items() if "service" in node}
          == {"world":"physics", "allocate":"allocator", "radio":"uwb", "score":"evaluation"}, "Services")
    return plan


class Allocator:
    def __init__(self, bootstrap):
        self.bootstrap, self.pending, self.expired = bootstrap, [], []
        self.seen = set()

    def on_boundary(self, context):
        self.ctx = context

    def step(self, inputs):
        now, end = self.ctx["t0_ns"], self.ctx["t1_ns"]
        grants = self.bootstrap if now == 0 else []
        start = now + 4_000_000
        ordered = sorted(self.pending, key=lambda r: (-r["priority"], r["deadline_ns"], r["request_id"]))
        self.pending = []
        for r in ordered:
            if start >= r["deadline_ns"]:
                self.expired.append(r["request_id"])
            elif grants or start < r["earliest_ns"]:
                self.pending.append(r)
            else:
                grants = [dict(grant_id="g"+str(self.ctx["step_id"]), request_id=r["request_id"],
                               pair=r["pair"], effective_ns=now, start_ns=start,
                               expires_ns=min(now+14_000_000, r["deadline_ns"]))]
        for r in inputs["requests"]:
            check(r["issued_ns"] == now and r["earliest_ns"] >= end and r["pair"] == ["rf", "rw"]
                  and r["request_id"] not in self.seen, "Invalid booking")
            self.seen.add(r["request_id"])
            self.pending.append(r)
        return {"grants": grants}


def antenna(pose, offset):
    # Rotate the body-frame lever arm by q, then translate to the map.
    w, *u = pose["q_wxyz"]
    def cross(a, b):
        return [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]
    v = cross(u, offset)
    return [p + d + 2*(w*s + c) for p, d, s, c in zip(pose["p_m"], offset, v, cross(u, v))]


class Radio:
    def __init__(self, cfg, measure, delay_ns, drop_every):
        self.radios = cfg["profile"]["radios"]
        self.seed, self.measure = cfg["seed"], measure
        self.delay_ns, self.drop_every = delay_ns, drop_every
        self.events = []

    def on_boundary(self, context):
        self.ctx = context

    def step(self, inputs):
        reports = []
        for g in inputs["grants"]:
            start = g["start_ns"]
            check(self.ctx["t0_ns"] <= start < g["expires_ns"] <= self.ctx["t1_ns"], "Grant interval")
            points = []
            for name in g["pair"]:
                radio = self.radios[name]
                row = max((r for r in inputs["poses"] if r["body_id"] == radio["body_id"]
                           and r["time_ns"] <= start), key=lambda r: r["time_ns"])
                points.append(antenna(row, MOUNTS[radio["mount_id"]]))
            seq = len(self.events) + 1
            exchange = "x" + g["grant_id"]
            seed = (self.seed + self.ctx["step_id"]) % 2**32
            distance, elapsed, samples, airtime, _ = self.measure(*points, seed)
            completed = start + elapsed
            lost = bool(self.drop_every and seq % self.drop_every == 0)
            status = "overrun" if completed > g["expires_ns"] else "lost" if lost else "ok"
            self.events.append(dict(exchange_id=exchange, grant_id=g["grant_id"], status=status,
                                    sample_age_ns=start-row["time_ns"], seed=seed, samples=samples,
                                    airtime_ns=airtime, points_m=points))
            if status == "ok":
                reports.append(dict(obs_id="o"+exchange, exchange_id=exchange, pair=g["pair"],
                                    measured_ns=start, completed_ns=completed,
                                    available_ns=completed+self.delay_ns, status="ok", range_m=distance))
        return {"observations": reports, "resources": {"as_of_ns": self.ctx["t1_ns"], "remaining_slots": 1}}


class Evaluation:
    def __init__(self):
        self.positions = []

    def step(self, inputs):
        self.positions.append([p["p_m"] for p in inputs["poses"]])
        return {}
