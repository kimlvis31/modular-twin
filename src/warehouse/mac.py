"""Half-duplex reservations, deterministic SINR capture and per-tag radio state ledger."""
from collections import Counter
import math
from twin_wire import check


def validate(cfg):
    if "mac" not in cfg:
        return
    m = cfg["mac"]
    check(type(m.get("parallel_limit",1)) is int and 1<=m.get("parallel_limit",1)<=8,
          "Expected 1..8 simultaneous exchanges")
    check(all(type(m[k]) in (int,float) for k in
              ("tx_dbm","reference_loss_db","noise_dbm","path_exponent","min_sinr_db",
               "sleep_ma","wake_ma","process_ma")),"MAC values")
    check(m["path_exponent"]>0 and min(m[k] for k in ("sleep_ma","wake_ma","process_ma"))>=0,
          "State currents")
    check(all(type(m[k]) is int and m[k]>0 for k in ("wake_us","timeout_us","process_us")),
          "State duration")
    if cfg.get("radio_profile"):
        check(m["timeout_us"]+m["process_us"]<=7000,"Timeout crosses decision window")
    else:
        check(m["wake_us"]+max(m["timeout_us"]+cfg["energy"]["frame_us"],
              250+3*cfg["energy"]["frame_us"])+m["process_us"]<=1000,"Radio cycle exceeds slot")


class Ledger:
    def __init__(self,cfg,tags,start,end):
        self.m,self.e = cfg["mac"],cfg["energy"]
        self.start,self.end = start,end
        self.tags = {name:[] for name in tags}

    def add(self,tag,at,state,ns):
        events = self.tags[tag]
        last = events[-1]["end_ns"] if events else self.start
        check(last<=at<=at+ns<=self.end,"Overlapping or out-of-window device state")
        if at>last:
            events.append(dict(state="sleep",start_ns=last,end_ns=at))
        if ns:
            events.append(dict(state=state,start_ns=at,end_ns=at+ns))
        return at+ns

    def exchange(self,names,at,frame,failed,delay):
        wake = self.m["wake_us"]*1000
        for i,tag in enumerate(names):
            t = self.add(tag,at-wake,"wake",wake)
            t = self.add(tag,t,"rx" if i else "tx",frame)
            if failed:
                t = self.add(tag,t,"timeout" if not i else "idle",self.m["timeout_us"]*1000)
            else:
                slack = max(0,delay-3*frame)
                t = self.add(tag,t,"idle",slack*2//5)
                t = self.add(tag,t,"tx" if i else "rx",frame)
                t = self.add(tag,t,"idle",slack-slack*2//5)
                t = self.add(tag,t,"rx" if i else "tx",frame)
            t = self.add(tag,t,"process",self.m["process_us"]*1000)
            check(t<=at+1_000_000-wake,"Frame or processing exceeds slot")

    def packets(self,names,legs,failed):
        wake = self.m["wake_us"]*1000
        guard = self.m.get("rx_guard_us",0)*1000
        until = 0
        for i,tag in enumerate(names):
            first_guard = guard if i else 0
            t = self.add(tag,legs[0]["tx_ns"]-wake-first_guard,"wake",wake)
            for j,leg in enumerate(legs):
                sending = i==j%2
                early = 0 if sending else guard
                tail = 0 if sending or not guard else leg["arrival_ns"]-leg["tx_ns"]
                t = self.add(tag,t,"idle",leg["tx_ns"]-early-t)
                t = self.add(tag,t,"tx" if sending else "rx",leg["air_ns"]+early+tail)
            if failed:
                t = self.add(tag,t,"timeout" if i==j%2 else "idle",self.m["timeout_us"]*1000)
            else:
                t = self.add(tag,t,"idle",max(0,math.ceil(legs[-1]["delay_ns"])-tail))
            t = self.add(tag,t,"process",self.m["process_us"]*1000)
            until = max(until,t+wake+guard)
        return until

    def finish(self,totals):
        breakdown = {}
        amps = {**self.e,**self.m,"timeout_ma":self.e["rx_ma"]}
        for tag,events in self.tags.items():
            self.add(tag,self.end,"sleep",0)
            durations = Counter()
            for event in events:
                durations[event["state"]] += event["end_ns"]-event["start_ns"]
            check(sum(durations.values())==self.end-self.start,"Radio clock")
            amount = self.e["volts"]*sum(amps[k+"_ma"]*v for k,v in durations.items())/1e9
            board = self.e["volts"]*self.m.get("board_ma",0)*(self.end-self.start)/1e9
            amount += board
            totals[tag] += amount
            breakdown[tag] = dict(energy_mj=amount,board_mj=board,durations_ns=dict(durations),events=events)
        return breakdown
