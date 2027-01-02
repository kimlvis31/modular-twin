"""Periodic local grants or grants received from the server over Wi-Fi."""
import json
import struct


class Module:
    def start(self,cfg):
        self.cfg = cfg
        self.state = {"grants":{}}

    def open_port(self,n,port,baud):
        return "cdc" if port=="J20" else f"uart/{baud}"

    def schedule(self,k):
        if not k or self.cfg["period"] and k%self.cfg["period"]==0:
            return [(a,t,1) for a in self.cfg["anchors"] for t in self.cfg["tags"]]
        return self.state["grants"].pop(str(k),[])

    def handle(self,event):
        if event["kind"]=="wire":
            if self.cfg["options"].get("local_brake_m") is not None:
                distance = event["frame"]["data"].get("range_m")
                if distance is not None:
                    yield {"op":"brake","value":distance<self.cfg["options"]["local_brake_m"]}
            yield {"op":"send","target":"server","payload":json.dumps(
                event["frame"],separators=(",",":")).encode()}
        elif event["kind"]=="wifi":
            msg = event["payload"]
            if msg[:1]==b"B":
                yield {"op":"brake","value":bool(msg[1])}
            elif msg[:1]==b"G" and not self.cfg["period"]:
                step,idx = struct.unpack(">IB",msg[1:6])
                if step>=event["step"]:
                    anchor = self.cfg["anchors"][idx]
                    grants = self.state["grants"].setdefault(str(step),[])
                    grants.extend([anchor,t,p] for t,p in zip(self.cfg["tags"],msg[6:],strict=True) if p)
