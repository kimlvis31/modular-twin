"""Shared medium with pair-local plug-ins, explicit delivery and evaluator-only truth."""
from collections import Counter
import itertools
from time import perf_counter
import math
from common.protocol import check
from evaluation import metrics
from radio import device
from network.pipeline import Pipeline


class Pair:
    def __init__(self, names, specs, policy, cfg, seed, stack, bodies=None):
        self.names = names
        self.inbox = []
        self.observation = None
        self.pipeline = Pipeline(names,specs,policy,cfg,seed,stack,bodies)

    def decide(self, context, free):
        now = context["t0_ns"]
        due = [r for r in self.inbox if r["available_ns"] <= now]
        self.inbox = [r for r in self.inbox if r["available_ns"] > now]
        due.sort(key=lambda r:(r["available_ns"],r["obs_id"]))
        if due and (not self.observation or due[-1]["measured_ns"]>=self.observation["measured_ns"]):
            self.observation = due[-1]
        self.age_ns = now-self.observation["measured_ns"] if self.observation else None
        self.stale = self.age_ns is not None and self.age_ns>self.pipeline.timing["valid_ns"]
        return self.pipeline.run(context,due,free)


class Network:
    def __init__(self, cfg, specs, policy, seed, scene, stack, measure, channel):
        self.cfg, self.measure, self.channel = cfg, measure, channel
        self.seed, self.policy = seed, policy
        modules = scene.get("radio_scene",{}).get("modules",{})
        owners = {key:info["device"] for key,info in modules.items()} or {k:k for k in scene["tracks"]}
        trucks = sorted(k for k,body in owners.items() if body.startswith("forklift"))
        people = sorted(k for k,body in owners.items() if body.startswith("worker"))
        self.pairs = {p:Pair(p,specs,policy,cfg,seed,stack,[owners[k] for k in p])
                      for p in itertools.product(trucks,people)}
        self.frames = []
        self.book = []
        self.stats = Counter()
        self.tags = Counter({n:0. for n in sorted(owners)})
        self.seen = {}
        self.history = None
        self.grid = {}
        self.last = {}
        self.wait = {}
        self.elapsed = 0
        self.decision_s = 0.
        self.budget = cfg.get("attempt_budget",cfg["slots"]*min(len(trucks),len(people)))

    def remember(self,names,qid,deadline):
        key = names,qid
        check(key not in self.seen and not (self.history and self.history(*key)),"Duplicate request ID")
        self.seen[key] = deadline

    def decide(self,ctx,world,budget):
        started = perf_counter()
        now,end = ctx["t0_ns"],ctx["t1_ns"]
        counts,cfg,decisions = self.stats,self.cfg,[]
        truth = world.at(now)[0]
        for names,pair in self.pairs.items():
            for obj,_ in pair.pipeline.nodes.values():
                if hasattr(obj,"on_serial_frames"):
                    from copy import deepcopy
                    obj.on_serial_frames(now,deepcopy(self.frames))
            out = pair.decide(ctx,min(cfg["slots"],budget))
            counts["delivered"] += len(out["observations"])
            risk = out["risks"][0]["level"] if out["risks"] else "unknown"
            for req in out["requests"]:
                qid = req["request_id"]
                self.remember(names,qid,req["deadline_ns"])
                counts["generated"] += 1
                self.book.append((names,qid,0,req["earliest_ns"],req["deadline_ns"],req["priority"]))
            obs = pair.observation
            d = dict(pair=names,risk=risk,age_ns=pair.age_ns,stale=pair.stale,
                     range_m=obs["range_m"] if obs and not pair.stale else None,
                     received=[o["obs_id"] for o in out["observations"]],
                     states=out["states"],risks=out["risks"],requests=out["requests"])
            decisions.append(d)
            metrics.evaluate(self.grid,names,now,end,d,math.dist(*(truth[n] for n in names)),cfg["threshold_m"])

        self.decision_s += perf_counter()-started
        return decisions

    def service(self):
        """Include every configured link, even ones that were never granted a slot."""
        s = self.stats
        flows = {}
        for pair in getattr(self,'links',self.pairs):
            key = "/".join(pair)
            flows[key] = dict(granted=s["grant/"+key],ok=s["success/"+key],
                              max_gap_ns=max(s["gap/"+key],self.elapsed-self.last.get(key,0)))
        def jain(field):
            xs = [v[field] for v in flows.values()]
            return sum(xs)**2/(len(xs)*sum(x*x for x in xs)) if any(xs) else None
        offered = s.get("initial",len(flows))+s["generated"]+s["requeued"]
        check(offered==s["attempts"]+s["expired"]+s["rejected"]+len(self.book),
              "Unaccounted MAC request")
        return dict(flows=flows,offered=offered,generated=s["generated"],requeued=s["requeued"],
                    capacity_wait=s["capacity_wait"],capacity_denied=s["capacity_denied"],
                    unserved=sum(v["granted"]==0 for v in flows.values()),
                    without_success=sum(v["ok"]==0 for v in flows.values()),
                    grant_jain=jain("granted"),success_jain=jain("ok"))

    def summary(self):
        s = self.stats
        reception = dict(crc_checked=s["crc_checked"],crc_passed=s["crc_passed"])
        phy = device.diagnostics(s)
        return dict(**reception,**{key:s[key] for key in ("attempts","ok","collision","lost","overrun","blocked","below_threshold",
                                             "retries","budget_denied","busy","expired","rejected","delivered",
                                             "occupied_ns","offered_ns")},
                    failure_reasons={k[8:]:v for k,v in s.items() if k.startswith("failure_")},
                    attempt_budget=self.budget,run_attempt_budget=self.cfg.get("run_attempt_budget"),
                    phy=phy,service=self.service(),
                    pending_reports=sum(len(p.inbox) for p in self.pairs.values()),
                    pending_requests=len(self.book),
                    mae_m=s["abs_error"]/s["ok"] if s["ok"] else None,
                    rmse_m=math.sqrt(s["sq_error"]/s["ok"]) if s["ok"] else None,
                    evaluation=metrics.summary(self.grid,s,sum(self.tags.values()),self.elapsed),
                    energy_mj=dict(self.tags))
