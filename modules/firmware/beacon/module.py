"""Broadcast on a local timer and report timestamps at listening anchors."""
import struct


class Module:
    def open_port(self,port,baud):
        return "cdc" if port=="J20" else f"uart/{baud}"

    def handle(self,state,e):
        if e["kind"]=="ready":
            c = e["config"]
            if c["role"]=="tag":
                state["sequence"] = state.get("sequence",0)+1
                data = struct.pack(">HI24x",c["address"],state["sequence"])
                return [dict(op="tx",after_ns=10000,payload=data)]
            return [dict(op="rx",timeout_ns=300000)]
        if e["kind"]=="rx_complete":
            return [dict(op="serial",payload=e["payload"][:6]+struct.pack(">Q",e["timestamp"])),
                    dict(op="sleep")]
        return [dict(op="sleep")]
