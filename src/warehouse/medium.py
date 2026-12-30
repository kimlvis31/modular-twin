"""Shared medium with pair-local plug-ins, explicit delivery and evaluator-only truth."""
from collections import Counter, defaultdict
from copy import deepcopy
import itertools
import math
from types import MappingProxyType

from module_registry import discover
from twin_wire import check, digest, encode
from uwb_profile import antenna, SCHEMAS, STATE, RISK, REQUEST, OBS, RESOURCE
from physics_worker import MOUNTS

SIGNATURES = {
    "estimate": ({"observations":OBS},{"states":STATE}),
    "risk": ({"states":STATE},{"risks":RISK}),
    "policy": ({"states":STATE,"risks":RISK,"resources":RESOURCE},{"requests":REQUEST}),
}


def resolve(selection):
    registry = discover()
    check(selection.keys() == SIGNATURES.keys(), "Expected estimate, risk and policy")
    specs = {}
    for role, name in selection.items():
        check(name in registry, "Unknown module "+name)
        m = registry[name].metadata
        check((m["inputs"],m["outputs"]) == SIGNATURES[role], f"Wrong ports for {role}")
        specs[role] = registry[name]
    return specs


def blocked(a, b, bounds):
    """Slab intersection with an axis-aligned box, positions in metres."""
    lo, hi = 0., 1.
    for p,q,L,H in zip(a,b,bounds[:3],bounds[3:],strict=True):
        if abs(q-p) < 1e-12:
            if not L <= p <= H:
                return False
            continue
        s,t = sorted(((L-p)/(q-p),(H-p)/(q-p)))
        lo,hi = max(lo,s), min(hi,t)
        if lo > hi:
            return False
    return True


def energy(volts, current_ma, ns):
    return volts*current_ma*ns/1e9


def rand(seed, *parts):
    return int(digest([seed,*parts])[:12],16)/2**48


def occupied(attempts):
    """One channel. The same tag cannot be booked twice in a slot."""
    counts = Counter(a["slot"] for a in attempts)
    return [counts[a["slot"]] > 1 for a in attempts]


class Pair:
    def __init__(self, names, specs, policy, cfg, seed, stack):
        self.names = names
        self.inbox = []
        self.observation = None
        self.modules = {}
        for role,spec in specs.items():
            obj = spec.load()
            self.modules[role] = obj
            if hasattr(obj, "close"):
                stack.callback(obj.close)
            if hasattr(obj, "start"):
                obj.start(dict(radios=list(names),bodies=list(names),threshold_m=cfg["threshold_m"],
                               policy=policy), int(digest([names,role,seed])[:8],16))

    def decide(self, context, free):
        now = context["t0_ns"]
        due = [r for r in self.inbox if r["available_ns"] <= now]
        self.inbox = [r for r in self.inbox if r["available_ns"] > now]
        due.sort(key=lambda r:(r["available_ns"],r["obs_id"]))
        if due:
            self.observation = due[-1]
        ports = dict(observations=due, resources=dict(as_of_ns=now, remaining_slots=free))
        for role,obj in self.modules.items():
            ins,outs = SIGNATURES[role]
            if hasattr(obj,"on_boundary"):
                obj.on_boundary(MappingProxyType(dict(context,instance_id=role+"_"+"_".join(self.names))))
            out = obj.step(MappingProxyType(deepcopy({p:ports[p] for p in ins})))
            check(isinstance(out,dict) and out.keys()==outs.keys(), "Adapter output")
            encode(out)
            for name,schema in outs.items():
                SCHEMAS[schema][1](out[name])
            ports.update(out)
        for request in ports["requests"]:
            check(request["pair"] == list(self.names) and request["issued_ns"] == now and
                  request["earliest_ns"] >= context["t1_ns"], "Request timing or pair")
        return ports


class Network:
    def __init__(self, cfg, specs, policy, seed, scene, stack, measure, channel):
        self.cfg, self.measure, self.channel = cfg, measure, channel
        self.seed, self.policy = seed, policy
        self.mounts = {"front":[.62,0,1.40],"tag":[.168,0,.41]} if "asset_hashes" in scene else MOUNTS
        trucks = [key for key in scene["tracks"] if key.startswith("forklift")]
        people = [key for key in scene["tracks"] if key.startswith("worker")]
        self.pairs = {p:Pair(p,specs,policy,cfg,seed,stack) for p in itertools.product(trucks,people)}
        self.book = [(p,"bootstrap",0,0,15_000_000) for p in self.pairs]
        self.stats = Counter()
        self.tags = Counter({n:0. for n in scene["tracks"]})
        self.seen = set()

    def step(self, ctx, rows, cargo):
        k, now, end = ctx["step_id"], ctx["t0_ns"], ctx["t1_ns"]
        cfg, e = self.cfg, self.cfg["energy"]
        ns = end-now
        counts = self.stats
        for name in self.tags:
            self.tags[name] += energy(e["volts"], e["idle_ma"], ns)
        attempts, decisions = [], []
        pending, self.book = self.book, []
        for names,pair in self.pairs.items():
            out = pair.decide(ctx,cfg["slots"])
            counts["delivered"] += len(out["observations"])
            risk = out["risks"][0]["level"] if out["risks"] else "unknown"
            for req in out["requests"]:
                qid = req["request_id"]
                check((names,qid) not in self.seen, "Duplicate request ID")
                self.seen.add((names,qid))
                self.book.append((names,qid,0,req["earliest_ns"],req["deadline_ns"]))
            obs = pair.observation
            decisions.append(dict(pair=names,risk=risk,range_m=obs["range_m"] if obs else None,
                                  received=[o["obs_id"] for o in out["observations"]],
                                  states=out["states"],risks=out["risks"],requests=out["requests"]))
        # The first two slots start at 1 and 2 ms. A retry is a new attempt within the same deadline.
        current = {r["body_id"]:r for r in rows if r["time_ns"]==now}
        points = {name:antenna(row, self.mounts["front" if name.startswith("forklift") else "tag"])
                  for name,row in current.items()}
        screens = {f"screen{i}":box for i,box in enumerate(cfg["screens"])}
        for key,(state,x,y) in cargo.items():
            if state in ("stored","waiting"):
                screens["pallet"+key] = [x-.45,y-.4,0,x+.45,y+.4,1.2]
        for name,row in current.items():
            x,y,_ = row["p_m"]
            screens[name] = [x-.45,y-.45,0,x+.45,y+.45,1.7]
        slots = defaultdict(list)
        for names,qid,retry,earliest,deadline in pending:
            slot = int(rand(self.seed,names,k,"slot",retry)*cfg["slots"])
            if earliest >= end:
                self.book.append((names,qid,retry,earliest,deadline))
                continue
            slot = max(slot, math.ceil((earliest-now)/1e6)-1)
            if slot >= cfg["slots"]:
                self.book.append((names,qid,retry,earliest,deadline))
            else:
                slots[slot].append((names,qid,retry,deadline))
        for slot in range(cfg["slots"]):
            group = slots[slot]
            start = now + (slot+1)*1_000_000
            used = set()
            active = []
            for names,qid,retry,deadline in group:
                if start>=deadline:
                    counts["expired"] += 1
                elif used.intersection(names):
                    counts["busy"] += 1
                    if slot+1 < cfg["slots"]:
                        slots[slot+1].append((names,qid,retry,deadline))
                    else:
                        counts["rejected"] += 1
                else:
                    active.append(dict(pair=names,slot=slot,request_id=qid,retry=retry,deadline=deadline))
                    used.update(names)
            for item,collision in zip(active,occupied(active)):
                names = item["pair"]
                a,b = names
                key = f"{a}-{b}-{k}-{slot}"
                d = math.dist(points[a],points[b])
                hidden = [tag for tag,box in screens.items()
                          if tag not in names and blocked(points[a],points[b],box)]
                channel = ("nlos" if hidden else "los") if self.channel=="auto" else self.channel
                loss = cfg["occluded_loss"] if hidden else cfg["loss"]
                failed = collision or rand(self.seed,names,k,slot,"loss") < loss
                status = "collision" if collision else "lost" if failed else "ok"
                frame = e["frame_us"]*1000
                measured = None
                if not failed:
                    seed = int(rand(self.seed,names,k,slot,"channel")*2**32)
                    measured,delay,samples,air,tof = self.measure(points[a],points[b],seed,channel)
                    frame = air//3 if air else frame
                    if start+delay > min(start+1_000_000,item["deadline"]):
                        status = "overrun"
                    else:
                        report = dict(obs_id="o"+key,exchange_id=key,pair=list(names),status="ok",
                                      measured_ns=start,completed_ns=start+delay,
                                      available_ns=start+delay+cfg["delay_ms"]*1_000_000,range_m=measured)
                        SCHEMAS[OBS][1]([report])
                        self.pairs[names].inbox.append(report)
                        item["report"] = report
                        counts["abs_error"] += abs(measured-d)
                        counts["sq_error"] += (measured-d)**2
                if status!="ok" and item["retry"] < cfg["retries"] and slot+1 < cfg["slots"]:
                    slots[slot+1].append((names,item["request_id"],item["retry"]+1,item["deadline"]))
                counts[status] += 1
                counts["attempts"] += 1
                counts["blocked"] += bool(hidden)
                counts["retries"] += int(item["retry"]>0)
                # Failed polls only consume one frame. Count offered frame-time separately from occupancy.
                frames = 1 if failed else 3
                counts["offered_ns"] += frame*frames
                for tag,tx in ((a,1 if failed else 2),(b,0 if failed else 1)):
                    ma = tx*e["tx_ma"]+(frames-tx)*e["rx_ma"]-frames*e["idle_ma"]
                    self.tags[tag] += energy(e["volts"],ma,frame)
                item.update(id=key,status=status,at_ns=start,channel=channel,obstacles=hidden,
                            distance_m=d, reading_m=measured,airtime_ns=frame*frames)
                attempts.append(item)
            if active:
                counts["occupied_ns"] += max(item["airtime_ns"] for item in active)
        return dict(decisions=decisions, attempts=attempts)

    def summary(self):
        s = self.stats
        return dict(**{key:s[key] for key in ("attempts","ok","collision","lost","overrun","blocked",
                                             "retries","busy","expired","rejected","delivered",
                                             "occupied_ns","offered_ns")},
                    pending_reports=sum(len(p.inbox) for p in self.pairs.values()),
                    pending_requests=len(self.book),
                    mae_m=s["abs_error"]/s["ok"] if s["ok"] else None,
                    rmse_m=math.sqrt(s["sq_error"]/s["ok"]) if s["ok"] else None,
                    energy_mj=dict(self.tags))
