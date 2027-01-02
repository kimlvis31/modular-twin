"""Reference firmware. Only local ticks, RX bytes and the board's serial command enter here."""
from struct import Struct

FRAME = Struct(">BBHHQQQ")
REPORT = Struct(">Hf")
POLL,RESPONSE,FINAL,RESULT = range(1,5)
TICKS = 64


def packet(kind,seq,src,dst,a=0,b=0,c=0):
    return FRAME.pack(kind,seq,src,dst,a,b,c)


class Module:
    def open_port(self,port,baud):
        return "cdc" if port=="J20" else f"uart/{baud}"

    def handle(self,state,e):
        now = e["clock"]
        sleep = [dict(op="sleep")]
        if e["kind"]=="ready":
            cfg = e["config"]
            state.clear()
            state.update(address=cfg["address"],phase=0)
            if cfg["role"]=="tag":
                return [dict(op="rx",timeout_ns=220000)]
            if not cfg.get("command"):
                return sleep
            seq,target = Struct(">BH").unpack(bytes.fromhex(cfg["command"]))
            state.update(seq=seq,peer=target,phase=POLL)
            return [dict(op="tx",after_ns=10000,payload=packet(POLL,seq,state["address"],target))]
        if e["kind"]=="tx_complete":
            state["last_tx"] = e["timestamp"]
            return sleep if state["phase"]==RESULT else [dict(op="rx",timeout_ns=250000 if state["phase"]==FINAL else 320000)]
        if e["kind"]!="rx_complete":
            return sleep
        kind,seq,src,dst,a,b,c = FRAME.unpack(e["payload"])
        if dst!=state["address"] or kind!=state["phase"]+1:
            return sleep
        if kind!=POLL and (src!=state["peer"] or seq!=state["seq"]):
            return sleep
        stamp = e["timestamp"]
        if kind==POLL:
            state.update(seq=seq,peer=src,first_rx=stamp,phase=RESPONSE)
            return [dict(op="tx",after_ns=100000,payload=packet(RESPONSE,seq,dst,src))]
        if kind==RESPONSE:
            at = now+150000*TICKS
            state["phase"] = FINAL
            return [dict(op="tx",at=at,payload=packet(FINAL,seq,dst,src,state["last_tx"],stamp,at))]
        if kind==FINAL:
            ra,da = b-a,c-b
            db,rb = state["last_tx"]-state["first_rx"],stamp-state["last_tx"]
            if min(ra,da,db,rb)<=0:
                return sleep
            tof = (ra*rb-da*db)/(ra+rb+da+db)/TICKS
            if tof<0:
                return sleep
            state["phase"] = RESULT
            return [dict(op="tx",after_ns=80000,payload=packet(RESULT,seq,dst,src,round(tof*1e6)))]
        if kind==RESULT:
            return [dict(op="serial",payload=REPORT.pack(src,a*.299792458/1e6)),*sleep]
        return sleep
