"""Shared medium with pair-local plug-ins, explicit delivery and evaluator-only truth."""
from collections import Counter, defaultdict
import itertools
from time import perf_counter
import math
from common.protocol import check, digest
from evaluation import metrics
from network import packets
from radio import device
from network.pipeline import Pipeline
from radio.profile import SCHEMAS, OBS
from radio.propagation import blocked, captured, link
from network.energy import Ledger, energy


def rand(seed, *parts):
    return int(digest([seed,*parts])[:12],16)/2**48


def occupied(attempts):
    """One channel. The same tag cannot be booked twice in a slot."""
    counts = Counter(a["slot"] for a in attempts)
    return [counts[a["slot"]] > 1 for a in attempts]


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
        # After priority, age and deadlines, group anchors by tag and host.
        # Rotate through hosts before advancing to the next worker.
        self.order = {}
        if len(trucks) > len({owners[k] for k in trucks}):
            for j,tag in enumerate(sorted(people,key=lambda k:(len(k),k))):
                for i,anchor in enumerate(trucks):
                    self.order[anchor,tag] = (j,i)
        self.book = [(p,"bootstrap",0,0,15_000_000,1) for p in self.pairs]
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

    def rank(self,entry,wait=None,last=None):
        wait = self.wait if wait is None else wait
        last = self.last if last is None else last
        pair,qid,retry,deadline,priority = entry
        key = "/".join(pair)
        return -priority-wait.get(key,0),last.get(key,-1),deadline,retry,self.order.get(pair,pair),qid

    def prepare_slots(self,world,slots,now,budget):
        """Batch independent PHY jobs without committing any future grants.

        A retry or a radio still in use can change the next winner. The live
        scheduler below remains authoritative for time, endpoints and order.
        """
        count = min(self.cfg["slots"],budget)
        if (count < 2 or self.cfg["mac"].get("parallel_limit",8)!=1
                or not getattr(self.measure,"batch_slots",False)
                or len(slots[0]) < count):
            return {}
        plan = []
        for slot,entry in enumerate(sorted(slots[0],key=self.rank)[:count]):
            pair,_,_,deadline,_ = entry
            t = now+(slot+1)*1_000_000
            if t >= deadline:
                break
            plan.append(dict(pair=pair,at_ns=t))
        if len(plan)<2:
            return {}
        packets.transmit(self,world,plan,None)
        return {(a["at_ns"],a["pair"]):a for a in plan}

    def decide(self,ctx,world,budget):
        started = perf_counter()
        now,end = ctx["t0_ns"],ctx["t1_ns"]
        counts,cfg,decisions = self.stats,self.cfg,[]
        truth = world.at(now)[0]
        for names,pair in self.pairs.items():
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

    def step(self,ctx,world):
        return packets.drive([self.events(ctx,world)], self.measure)[0]

    def events(self,ctx,world):
        k,now,end = ctx["step_id"],ctx["t0_ns"],ctx["t1_ns"]
        self.elapsed = end
        self.seen = {key:t for key,t in self.seen.items() if t>now}
        cfg,e = self.cfg,self.cfg["energy"]
        counts = self.stats
        limit = cfg.get("run_attempt_budget")
        budget = self.budget if not limit else min(self.budget,max(0,limit-counts["attempts"]))
        mac = cfg.get("mac")
        waveform = "radio_profile" in cfg
        ledger = Ledger(cfg,self.tags,now,end) if mac else None
        if not ledger:
            for name in self.tags:
                self.tags[name] += energy(e["volts"],e["idle_ma"],end-now)
        attempts = []
        pending,self.book = self.book,[]
        decisions = self.decide(ctx,world,budget)

        slots = defaultdict(list)
        busy = Counter()
        for names,qid,retry,earliest,deadline,priority in pending:
            slot = 0 if mac else int(rand(self.seed,names,k,"slot",retry)*cfg["slots"])
            slot = max(slot,math.ceil((earliest-now)/1e6)-1)
            if deadline<=now:
                counts["expired"] += 1
            elif slot>=cfg["slots"]:
                self.book.append((names,qid,retry,earliest,deadline,priority))
            else:
                slots[slot].append((names,qid,retry,deadline,priority))
        # Only the live MAC may consume a result, account for energy or release a report.
        temporal = getattr(self.measure,"temporal",None)
        if temporal:
            temporal.prepare(self,ctx,slots,budget,world.start_s)
        prepared = (self.prepare_slots(world,slots,now,budget)
                    if waveform and mac and not cfg.get("rt_events") else {})
        denied = set()
        for slot in range(cfg["slots"]):
            start = now+(slot+1)*1_000_000
            used,active = set(),[]
            if temporal and hasattr(temporal,"ready"):
                temporal.ready(self,k,slots,slot,start,budget-len(attempts),busy)
            for entry in sorted(slots[slot],key=self.rank):
                names,qid,retry,deadline,priority = entry
                if start>=deadline:
                    counts["expired"] += 1
                elif len(attempts)+len(active)>=budget:
                    denied.add("/".join(names))
                    counts["budget_denied"] += 1
                    counts["rejected"] += 1
                elif mac and len(active)>=mac.get("parallel_limit",8):
                    counts["capacity_wait"] += 1
                    if slot+1<cfg["slots"]:
                        slots[slot+1].append(entry)
                    else:
                        denied.add("/".join(names))
                        counts["rejected"] += 1
                        counts["capacity_denied"] += 1
                elif used.intersection(names) or max(busy[n] for n in names)>start:
                    counts["busy"] += 1
                    if slot+1<cfg["slots"]:
                        slots[slot+1].append(entry)
                    else:
                        denied.add("/".join(names))
                        counts["rejected"] += 1
                else:
                    active.append(dict(pair=names,slot=slot,request_id=qid,retry=retry,deadline=deadline,
                                       priority=priority,at_ns=start,id=f"{names[0]}-{names[1]}-{k}-{slot}"))
                    used.update(names)
                    flow = "/".join(names)
                    counts["gap/"+flow] = max(counts["gap/"+flow],start-self.last.get(flow,0))
                    self.last[flow] = start
                    counts["grant/"+flow] += 1
            if not active:
                continue
            if waveform:
                ready = (temporal.resolve(k,start,active[0]["pair"]) if temporal
                         else prepared.get((start,active[0]["pair"])))
                if ready is None:
                    yield from packets.events(self,world,active,start)
                else:
                    active[0].update(ready)
                    packets.account(counts,active[0])
            else:
                self.simple(world,active,start)
            offered = []
            for item in active:
                names,key = item["pair"],item["id"]
                failed = item["status"]!="ok"
                if not failed:
                    done = item["completed_ns"]
                    if done>min(start+1_000_000,item["deadline"]):
                        item.update(status="overrun",failure="deadline")
                    else:
                        measured = item["reading_m"]
                        report = dict(obs_id="o"+key,exchange_id=key,pair=list(names),status="ok",
                                      measured_ns=start,completed_ns=done,
                                      available_ns=done+cfg["delay_ms"]*1_000_000,range_m=measured)
                        SCHEMAS[OBS][1]([report])
                        self.pairs[names].inbox.append(report)
                        item["report"] = report
                        err = measured-item["distance_m"]
                        counts["abs_error"] += abs(err)
                        counts["sq_error"] += err**2
                if item["status"]!="ok":
                    item["reading_m"] = None
                    if cfg.get("reception_model")!="ideal" and item["retry"]<cfg["retries"] and slot+1<cfg["slots"]:
                        counts["requeued"] += 1
                        slots[slot+1].append((names,item["request_id"],item["retry"]+1,
                                              item["deadline"],item["priority"]))
                if "reception_model" in cfg:
                    item["measurement_valid"] = item["status"]=="ok"
                if "failure" in item:
                    counts["failure_"+item["failure"]] += 1
                if item["status"]=="ok":
                    counts["success/"+"/".join(names)] += 1
                counts[item["status"]] += 1
                counts["attempts"] += 1
                counts["blocked"] += (item["channel"]=="nlos" if cfg.get("rt_events")
                                      else bool(item["obstacles"]))
                counts["retries"] += int(item["retry"]>0)
                frames = len(item["legs"]) if waveform else 1 if failed else 3
                frame = item["legs"][0]["air_ns"] if waveform else item["frame_ns"]
                item["airtime_ns"] = frame*frames
                counts["offered_ns"] += frame*frames
                if waveform:
                    offered.extend((l["tx_ns"],l["tx_ns"]+frame) for l in item["legs"])
                    until = ledger.packets(names,item["legs"],failed)
                    for tag in names:
                        busy[tag] = until
                elif ledger:
                    ledger.exchange(names,start,frame,failed,item.get("completed_ns",start)-start)
                else:
                    for i,tag in enumerate(names):
                        tx = (frames+1-i)//2
                        ma = tx*e["tx_ma"]+(frames-tx)*e["rx_ma"]-frames*e["idle_ma"]
                        self.tags[tag] += energy(e["volts"],ma,frame)
                attempts.append(item)
            if waveform:
                last = start
                for a,b in sorted(offered):
                    counts["occupied_ns"] += max(0,b-max(a,last))
                    last = max(last,b)
            else:
                counts["occupied_ns"] += max(item["airtime_ns"] for item in active)
        for key in denied:
            self.wait[key] = self.wait.get(key,0)+1
        for item in attempts:
            self.wait.pop("/".join(item["pair"]),None)
        if temporal:
            temporal.finish(k)
        result = dict(decisions=decisions,attempts=attempts)
        if ledger:
            result["devices"] = ledger.finish(self.tags)
        return result

    def simple(self,world,active,start):
        """Single-estimate MATLAB profiles."""
        cfg = self.cfg
        mac = cfg.get("mac")
        points,boxes = world.at(start)
        scene_ns = world.start_s*10**9+start
        channels = {}
        def sample(pair):
            a,b = pair
            obstacles = {name:box for name,box in boxes.items() if name not in pair}
            return link(points[a],points[b],obstacles,cfg.get("propagation"),self.seed,sorted(pair),scene_ns)
        for item in active:
            pair = item["pair"]
            channels[pair] = sample(pair)
        losses = {pair:ch.get("loss_db",0.) for pair,(_,ch) in channels.items()}
        if mac:
            for item in active:
                for other in active:
                    if item is not other:
                        cross = other["pair"][0],item["pair"][1]
                        losses[cross] = sample(cross)[1].get("loss_db",0.)
        for item,collision in zip(active,occupied(active)):
            pair = item["pair"]
            a,b = pair
            hidden,paths = channels[pair]
            channel = ("nlos" if hidden else "los") if self.channel=="auto" else self.channel
            weak = False
            if mac:
                sinr = captured(item,active,points,mac,losses)
                alone = captured(item,[item],points,mac,losses)
                item.update(sinr_db=sinr,snr_db=alone)
                weak = alone<mac["min_sinr_db"]
                collision = not weak and sinr<mac["min_sinr_db"]
                self.stats["below_threshold"] += int(weak)
            loss = cfg["occluded_loss"] if hidden else cfg["loss"]
            failed = collision or weak or rand(self.seed,pair,scene_ns,"loss")<loss
            item.update(status="collision" if collision else "lost" if failed else "ok",
                        propagation=paths,channel=channel,obstacles=hidden,distance_m=math.dist(points[a],points[b]),
                        frame_ns=cfg["energy"]["frame_us"]*1000)
            if failed:
                item["failure"] = "below_threshold" if weak else "interference" if collision else "dropout"
            else:
                seed = packets.stream(self.seed,pair,scene_ns,"channel")
                measured,delay,_,air,_ = self.measure(points[a],points[b],seed,channel)
                item.update(reading_m=measured,completed_ns=start+delay)
                if air:
                    item["frame_ns"] = air//3

    def service(self):
        """Include every configured link, even ones that were never granted a slot."""
        s = self.stats
        flows = {}
        for pair in self.pairs:
            key = "/".join(pair)
            flows[key] = dict(granted=s["grant/"+key],ok=s["success/"+key],
                              max_gap_ns=max(s["gap/"+key],self.elapsed-self.last.get(key,0)))
        def jain(field):
            xs = [v[field] for v in flows.values()]
            return sum(xs)**2/(len(xs)*sum(x*x for x in xs)) if any(xs) else None
        offered = len(flows)+s["generated"]+s["requeued"]
        check(offered==s["attempts"]+s["expired"]+s["rejected"]+len(self.book),
              "Unaccounted MAC request")
        return dict(flows=flows,offered=offered,generated=s["generated"],requeued=s["requeued"],
                    capacity_wait=s["capacity_wait"],capacity_denied=s["capacity_denied"],
                    unserved=sum(v["granted"]==0 for v in flows.values()),
                    without_success=sum(v["ok"]==0 for v in flows.values()),
                    grant_jain=jain("granted"),success_jain=jain("ok"))

    def summary(self):
        s = self.stats
        reception = {}
        if "reception_model" in self.cfg:
            reception = dict(reception_model=self.cfg["reception_model"],unavailable=s["unavailable"],
                             crc_checked=s["crc_checked"],crc_passed=s["crc_passed"])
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
