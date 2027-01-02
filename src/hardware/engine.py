"""Discrete radio interrupts. Device programs see only local ticks and decoded bytes."""
from heapq import heappush, heappop
import math
import random
from common.protocol import check, digest
from radio.device import AIR_NS
from radio.event_rt import ray_rows

# 64 ticks/ns is a simulation resolution, not a calibrated board oscillator.
TICKS = 64


class Radio:
    def __init__(self, name, profile, role, chip, state):
        self.name = name
        self.rate = round((1+profile["clock_ppm"][role]*1e-6)*1e9)*TICKS
        self.offset = chip.get("offset_ticks",0)
        self.rate = round(self.rate*(1+chip.get("trim_ppm",0)*1e-6))
        self.state = state
        self.mode = "sleep"
        self.generation = 0

    def clock(self,ns):
        return round(ns*self.rate/1e9)+self.offset

    def global_ns(self,ticks):
        return round((ticks-self.offset)*1e9/self.rate)


def seed_for(seed,tx,rx,ns,key):
    return int(digest([seed,sorted((tx,rx)),ns,key])[:8],16)


def reception(cfg,seed,leg,others):
    mac = cfg["mac"]
    rf = leg["propagation"]
    at,tx,rx = leg["scene_ns"],leg["tx"],leg["rx"]
    if rf["first_ns"] is None or rf["loss_db"] is None:
        return None
    level = mac["tx_dbm"]-rf["loss_db"]
    leg["snr_db"] = level-mac["noise_dbm"]
    if cfg["hardware"].get("sensitivity_dbm") is not None and level<cfg["hardware"]["sensitivity_dbm"]:
        leg["status"] = "below_threshold"
        return None
    interference = []
    for other in others:
        delta = other["scene_ns"]-at
        if other["tx_id"]==leg["tx_id"] or not other["propagation"]["paths"]:
            continue
        interference.append(dict(seed=other["payload_seed"],address=other["address"],
            payload=other["payload"],rays=ray_rows(other["propagation"]),offset_ns=delta))
    leg["interferers"] = interference
    opts = dict(cfg["radio_profile"],mode="sionna",scene_ns=at,
        channel_number=cfg["device"]["channel"],payload=leg["payload"],address=leg["address"],
        rays=ray_rows(rf),noise_relative_db=mac["noise_dbm"]-mac["tx_dbm"],
        interferers=interference,**{k:leg[k] for k in ("payload_seed","block_seed","noise_seed","jitter_seed")})
    span = cfg.get("fidelity",{}).get("iq_ns")
    if span:
        opts["capture_iq"] = span[0]<=leg["tx_ns"]<span[1]
    return leg["distance_m"],leg["channel"],opts


class Interval:
    """A firmware reservation. All concurrent transmitters share the same queue."""
    def __init__(self,cfg,seed,origin,plan,programs,states,roles):
        self.start,self.end = plan["begin"],plan["end"]
        self.cfg,self.seed,self.origin = cfg,seed,origin
        self.queue,self.events,self.legs = [],[],[]
        self.count = 0
        self.radios = {}
        self.plan = plan
        self.programs = programs
        self.tx_count = 0
        self.cause = None
        self.now = self.start
        for name,config in sorted(plan["devices"].items()):
            r = Radio(name,cfg["radio_profile"],roles[name],cfg["hardware"]["chips"].get(name,{}),
                      states.setdefault(name,{}))
            self.radios[name] = r
            self.enqueue(self.start,0,name,"boot",config)

    def enqueue(self,t,rank,name,op,data):
        check(self.now<=t<self.end,"Firmware operation outside its reserved interval")
        self.count += 1
        check(self.count<=100000,"Firmware did not yield")
        heappush(self.queue,(t,rank,self.count,name,op,data,self.cause))

    def log(self,name,kind,**data):
        uid = f'{self.plan["id"]}:{len(self.events)}'
        self.events.append(dict(id=uid,parent=self.cause,ns=self.now,device=name,kind=kind,**data))
        return uid

    def mode(self,r,value):
        if r.mode!=value:
            r.generation += 1
            r.mode = value
            self.log(r.name,"state",state=value)

    def callback(self,r,kind,**data):
        self.cause = self.log(r.name,"firmware",interrupt=kind)
        event = dict(kind=kind,clock=r.clock(self.now),**data)
        for cmd in self.programs[r.name].handle(r.state,event) or ():
            op = cmd["op"]
            delay = self.cfg.get("system",{}).get("options",{}).get("mcu_ns",0)
            when = self.now+delay
            if "at" in cmd:
                when = r.global_ns(cmd["at"])
            elif "after_ns" in cmd:
                when = r.global_ns(event["clock"]+cmd["after_ns"]*TICKS)
            self.enqueue(max(when,self.now+delay),3,r.name,op,cmd)

    def action(self,r,op,data):
        if op=="boot":
            self.mode(r,"wake")
            self.enqueue(self.now+self.cfg["mac"]["wake_us"]*1000,1,r.name,"awake",data)
        elif op=="awake":
            self.mode(r,"idle")
            self.callback(r,"ready",config=data)
        elif op=="timer":
            self.callback(r,"timer",token=data["token"])
        elif op=="cancel":
            from heapq import heapify
            self.queue[:] = [q for q in self.queue if not(q[3]==r.name and q[4] in ("timer","tx","rx")
                             and q[5].get("token")==data["token"])]
            heapify(self.queue)
        elif op=="timeout":
            if r.mode=="rx" and r.generation==data:
                self.mode(r,"idle")
                self.callback(r,"rx_timeout")
        elif op=="rx":
            check(r.mode=="idle","Receiver is not idle")
            self.mode(r,"rx")
            if data.get("timeout_ns"):
                self.enqueue(r.global_ns(r.clock(self.now)+data["timeout_ns"]*TICKS),2,
                             r.name,"timeout",r.generation)
        elif op in ("sleep","idle","off"):
            check(r.mode in ("rx","idle"),"Busy or sleeping radio")
            self.mode(r,op)
        elif op=="wake":
            check(r.mode in ("sleep","off"),"Radio already active")
            self.mode(r,"wake")
            self.enqueue(self.now+self.cfg["mac"]["wake_us"]*1000,1,r.name,"awake",data.get("config",{}))
        elif op=="tx":
            check(r.mode=="idle","TX while radio is busy or asleep")
            payload = data["payload"]
            check(isinstance(payload,bytes) and len(payload)==30,"Expected 30 bytes before hardware CRC")
            self.mode(r,"tx")
            self.tx_count += 1
            stamp = r.clock(self.now)
            uid = self.log(r.name,"tx",payload=payload.hex(),stamp=stamp)
            self.cause = uid
            self.enqueue(self.now+AIR_NS,1,r.name,"sent",stamp)
            self.outgoing.append((r.name,uid,payload.hex()))
        elif op=="sent":
            self.mode(r,"idle")
            self.callback(r,"tx_complete",timestamp=data)
        elif op=="serial":
            self.log(r.name,"serial_write",payload=data["payload"].hex())
        else:
            raise ValueError("Unsupported radio command "+op)

    def trace(self):
        # Freeze all listeners only after handling every command at this timestamp.
        # A receiver can open between launch and first-path arrival.
        names = [n for n,r in self.radios.items() if r.mode not in ("tx","off")]
        if not names:
            return
        txs = [tx for tx,_,_ in self.outgoing]
        t = self.now
        base = self.origin+t
        paths = yield "trace",(base,txs,names)
        for tx,uid,payload in self.outgoing:
            for name in names:
                a,b,rf = paths[tx,name]
                arrival = None if rf["first_ns"] is None else t+math.ceil(rf["first_ns"])
                leg = dict(name="frame",tx_id=uid,tx=tx,rx=name,tx_ns=t,scene_ns=base,arrival_ns=arrival,
                    tx_m=a,rx_m=b,distance_m=math.dist(a,b),propagation=rf,channel="los" if rf["los"] else "nlos",
                    air_ns=AIR_NS,crc_checked=False,status="no_signal",payload=payload,address=int(payload[:8],16),
                    interferers=[],obstacles=[],snr_db=None,sinr_db=None)
                for key in ("payload","block","noise","jitter"):
                    leg[key+"_seed"] = seed_for(self.seed,tx,name,base,key)
                self.legs.append(leg)
                self.cause = uid
                if arrival is not None:
                    self.enqueue(arrival,4,name,"arrival",leg)

    def run(self):
        while self.queue:
            self.now = self.queue[0][0]
            self.outgoing = []
            while self.queue and self.queue[0][0]==self.now:
                _,_,_,name,op,data,self.cause = heappop(self.queue)
                r = self.radios[name]
                if op=="arrival":
                    leg = data
                    self.log(name,"arrival",tx_id=leg["tx_id"])
                    if r.mode!="rx":
                        leg["status"] = "rx_disabled"
                        continue
                    self.enqueue(self.now+AIR_NS,1,name,"decode",(leg,r.generation))
                elif op=="decode":
                    leg,generation = data
                    if generation!=r.generation:
                        leg["status"] = "rx_disabled"
                        continue
                    others = [x for x in self.legs if x["rx"]==name and x["arrival_ns"] is not None
                              and abs(x["arrival_ns"]-leg["arrival_ns"])<AIR_NS]
                    job = reception(self.cfg,self.seed,leg,others)
                    if job is None:
                        continue
                    result, = yield "receive",[job]
                    check(result["air_ns"]==AIR_NS,"Unexpected PHY duration")
                    leg.update(result)
                    self.cause = self.log(name,"rx",status=leg["status"],tx_id=leg["tx_id"])
                    self.mode(r,"idle")
                    if leg["status"]=="ok":
                        check(leg.get("crc_ok") and leg.get("crc_checked"),"Missing hardware CRC")
                        prof = self.cfg["radio_profile"]
                        jitter = random.Random(leg["jitter_seed"]).gauss(0,prof["jitter_ns"])
                        delay = max(0.,leg["tof_ns"]+sum(prof["antenna_ns"])+jitter)
                        leg.update(delay_ns=delay,rx_ns=round(leg["tx_ns"]+delay),rx_end_ns=self.now)
                        stamp = r.clock(leg["tx_ns"]+delay)
                        if self.cfg.get("fidelity"):
                            leg.update(rx_ticks=stamp,jitter_ns=jitter,antenna_ns=prof["antenna_ns"])
                        self.callback(r,"rx_complete",payload=bytes.fromhex(leg["decoded_hex"]),timestamp=stamp)
                    else:
                        self.callback(r,"rx_error",status=leg["status"])
                else:
                    self.action(r,op,data)
            if self.outgoing:
                yield from self.trace()
        for r in self.radios.values():
            check(r.mode in ("sleep","off"),"Firmware must release the radio before its reservation ends")
        return dict(id=self.plan["id"],at_ns=self.plan["begin"],events=self.events,legs=self.legs,
                    tx_count=self.tx_count)
