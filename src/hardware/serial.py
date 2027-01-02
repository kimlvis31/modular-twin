"""Full-duplex serial transport. Packetization belongs to the endpoint adapters."""
import math
from common.protocol import check


class Ports:
    def __init__(self,settings):
        self.cfg = settings
        self.state = {}

    def transfer(self,host,direction,now,data):
        check(isinstance(data,bytes) and data,"Expected serial bytes")
        key = direction+"/"+host
        state = self.state.setdefault(key,dict(free=0))
        baud = self.cfg["baud"]
        check(baud>0 and self.cfg["buffer"]>0,"Invalid serial settings")
        begin = max(state["free"],now)
        queued = math.ceil((begin-now)*baud/1e10)
        status = "ok"
        if host in self.cfg.get("disconnected",[]):
            status = "disconnected"
        elif queued+len(data)>self.cfg["buffer"]:
            status = "overflow"
        chunks = []
        if status=="ok":
            for offset in range(0,len(data),self.cfg["chunk"]):
                block = data[offset:offset+self.cfg["chunk"]]
                at = begin+math.ceil((offset+len(block))*1e10/baud)
                chunks.append((at,block.hex()))
            state["free"] = at
        return dict(host=host,direction=direction,ns=now,status=status,chunks=chunks,
                    done_ns=state["free"] if chunks else now)

    @staticmethod
    def receive(record):
        return b"".join(bytes.fromhex(block) for _,block in record["chunks"])
