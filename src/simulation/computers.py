"""Discrete events for the computer and network domains, owned by the global clock."""
from copy import deepcopy
from heapq import heappush,heappop,heapify
from common.protocol import check,encode
from core.domains import engine,program,topology
from network.pipeline import timing


class Computers:
    def __init__(self,cfg,inventory,firmware,policy,seed,stack):
        self.cfg,self.inventory = cfg,inventory
        self.spec = sys = cfg["system"]
        self.links = topology(cfg,inventory)
        self.hosts = hosts = {}
        for n,link in sorted(self.links.items()):
            hosts.setdefault(link["host"],[]).append(n)
        tags = sorted(n for n,row in inventory.items() if row["role"]=="tag")
        self.wire = engine(cfg,"wired").create(cfg,self.links)
        self.wifi = engine(cfg,"wireless").create(cfg,seed)
        self.options = opt = sys["options"]
        self.timing = timing(cfg)
        self.period = opt.get("period_windows",self.timing["periods"]["fixed"] if policy=="fixed" else 0)
        check(type(self.period) is int and self.period>=0,"Expected nonnegative request interval")
        self.nodes = {}
        self.state = dict(seq=0,queue=[],busy={},timers={},brakes={},ready=[],step=0,now=0)
        self.cards = {g:program(g,name) for g,name in sys["modules"].items()}
        check(self.cards["controller"].metadata["topics"]==self.cards["server"].metadata["topics"],
              "Incompatible controller and server message formats")
        self.actuate = engine(cfg,"actuation")
        for name in [*hosts,"server"]:
            group = "server" if name=="server" else "controller"
            app = self.nodes[name] = engine(cfg,group).create(self.cards[group])
            config = dict(id=name,tags=tags,period=self.period,options=opt,window_ns=10**9//cfg["rate_hz"])
            if name=="server":
                config.update(hosts=hosts,timing=self.timing,threshold_m=cfg["threshold_m"],
                              brake=cfg.get("interactive",{}).get("policy","risk")=="risk"
                              and opt.get("local_brake_m") is None)
            else:
                config.update(anchors=hosts[name])
            app.initialize(config)
            stack.callback(app.shutdown)
            self.enqueue(0,name,"start",{})
        for n,link in self.links.items():
            port,baud = link["port"],cfg["serial_port"]["baud"]
            device = getattr(firmware[n],"open_port",lambda *_:None)(port,opt.get("device_baud",baud))
            host = self.nodes[link["host"]].open_port(n,port,baud)
            self.wire.open(n,device if opt.get("initialize_ports",True) else None,host)

    def checkpoint(self):
        return dict(clock=self.state,wire=self.wire.state,wifi=self.wifi.state,
                    programs={n:p.save_state() for n,p in self.nodes.items()})

    def restore(self,saved):
        self.state = saved["clock"]
        heapify(self.state["queue"])
        self.wire.state = saved["wire"]
        self.wifi.state = saved["wifi"]
        for n,p in self.nodes.items():
            p.load_state(saved["programs"][n])

    def enqueue(self,at,name,kind,data):
        st = self.state
        check(type(at) is int and at>=st["now"] and name in self.nodes,"Invalid event destination or time")
        st["seq"] += 1
        heappush(st["queue"],[at,st["seq"],name,kind,data])

    def log(self,ns,name,kind,**fields):
        key = f"sys/{self.state['step']}/{len(self.events)}"
        self.events.append(dict(id=key,ns=ns,device=name,kind=kind,parent=fields.pop("parent",None),**fields))
        return key

    def command(self,at,name,cmd):
        op = cmd["op"]
        st = self.state
        if op=="send":
            target = cmd["target"]
            check((name=="server" and target in self.hosts) or
                  (name in self.hosts and target=="server"),"Invalid network route")
            packet = self.wifi.send(at,name,target,bytes.fromhex(cmd["payload"]))
            key = self.log(at,name,"wifi",packet=packet,status=packet["status"])
            if packet["status"]=="ok":
                self.enqueue(packet["done_ns"],target,"wifi",dict(packet,parent=key))
        elif op=="brake":
            check(name in self.hosts and type(cmd["value"]) is bool,"Controller brake command required")
            if self.options.get("vehicle_commands",True) and self.cfg.get("interactive",{}).get("policy")!="observe":
                self.enqueue(at+self.options.get("actuation_ns",0),name,"apply",dict(value=cmd["value"]))
        elif op in ("timer","cancel"):
            token = name+"/"+str(cmd["token"])
            st["timers"][token] = seq = st["timers"].get(token,0)+1
            if op=="timer":
                delay = cmd["after_ns"]
                check(type(delay) is int and delay>0,"Nonpositive timer interval")
                ppm = self.spec["clocks"].get(name,{}).get("ppm",0)
                self.enqueue(at+max(1,round(delay/(1+ppm/1e6))),name,"timer",
                             dict(token=cmd["token"],generation=seq))
        elif op=="publish":
            self.publications.append(dict(ns=at,device=name,topic=cmd["topic"],value=cmd["value"]))
            if cmd["topic"]=="links" and name=="server":
                self.decisions = cmd["value"]
            else:
                self.log(at,name,"publication",topic=cmd["topic"],value=cmd["value"])
        elif op=="frame" and name=="server":
            self.frames.append(cmd["frame"])
        elif op=="observation" and name=="server":
            self.reports.append(cmd["value"])
        else:
            raise ValueError(f"Unsupported {name} operation {op}")

    def drain(self,until):
        st = self.state
        q = st["queue"]
        count = 0
        while q and q[0][0]<=until:
            at,seq,name,kind,data = heappop(q)
            check(at>=st["now"],"Retroactive event")
            st["now"] = at
            count += 1
            check(count<=100000,"Non-yielding event loop")
            if kind=="complete":
                for cmd in data:
                    self.command(at,name,cmd)
                continue
            if kind=="apply":
                st["brakes"][name] = data["value"]
                self.log(at,name,"actuation",brake=data["value"])
                continue
            if kind=="timer" and st["timers"].get(name+"/"+str(data["token"]))!=data["generation"]:
                continue
            busy = st["busy"].get(name,0)
            if at<busy:
                self.enqueue(busy,name,kind,data)
                continue
            local = self.spec["clocks"].get(name,{})
            stamp = round(at*(1+local.get("ppm",0)/1e6))+local.get("offset_ns",0)
            event = dict(kind=kind,ns=at,clock_ns=stamp,step=st["step"])
            if kind=="wifi":
                event.update(source=data["source"],payload=bytes.fromhex(data["payload"]))
            else:
                event.update(data)
            group = "server" if name=="server" else "controller"
            delay = self.options.get(group+"_ns",0)
            check(type(delay) is int and delay>=0,"Invalid processing delay")
            st["busy"][name] = at+delay
            self.log(at,name,"dispatch",event=kind,done_ns=at+delay,clock_ns=stamp,
                     packet_seq=data.get("seq"),source=data.get("source"),
                     parent=data.get("parent") or data.get("frame",{}).get("serial_id"))
            actions = self.nodes[name].handle(event)
            for cmd in actions:
                if cmd["op"]=="send":
                    cmd["payload"] = cmd["payload"].hex()
            if actions:
                if delay:
                    self.enqueue(at+delay,name,"complete",actions)
                else:
                    for cmd in actions:
                        self.command(at,name,cmd)
        st["now"] = until

    def begin(self,ctx):
        self.state["step"] = ctx["step_id"]
        self.events,self.publications,self.decisions,self.frames,self.reports = [],[],[],[],[]
        now = ctx["t0_ns"]
        self.wire.prune(now)
        self.drain(now)
        self.enqueue(now,"server","tick",{})
        self.drain(now)

    def offers(self,k,now,nodes=None):
        requests = []
        for name,anchors in self.hosts.items():
            for a,t,priority in (nodes or self.nodes)[name].schedule(k):
                check(a in anchors and self.inventory[t]["role"]=="tag","Invalid controller grant")
                requests.append(((a,t),"bootstrap" if not k else f"q{k-1}",now,
                                 now+15_000_000,priority))
        return requests

    def finish(self,ctx):
        self.drain(ctx["t1_ns"]-1)
        return self.actuate.create(self.hosts,ctx["step_id"]+1,ctx["t1_ns"],self.state["brakes"])
