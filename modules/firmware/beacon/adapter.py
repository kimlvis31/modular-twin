"""A periodic one-to-many transmission, with no replies and no range oracle."""
import struct


class Adapter:
    def __init__(self):
        self.state = {}

    def build_schedule(self,clock,inventory,requests,options):
        """Expand fixed requests using the same admission and command rules as live execution."""
        return self.plan(clock,inventory,requests,options)

    def dependencies(self,plan,calendar):
        # Each provisioned sender advances once on ready, even if nobody decodes it.
        initial = {n:{} for n in plan["devices"]}
        for n,config in plan["devices"].items():
            if config["role"]=="tag":
                previous = calendar.get(n,0)
                initial[n]["sequence"] = previous
                calendar[n] = previous+1
        return initial

    def plan(self,clock,inventory,requests,options):
        now,end,k = clock
        tags = sorted(n for n,d in inventory.items() if d["role"]=="tag")
        anchors = [n for n,d in inventory.items() if d["role"]=="anchor"]
        period = options.get("period_windows",1)
        if k%period:
            return []
        tag = tags[(k//period)%len(tags)]
        return [dict(id=f"b{k}",begin=now+950000,end=now+1950000,
                     devices={name:{} for name in [tag,*anchors]})]

    def read(self,source,packet,inventory):
        address,seq,stamp = struct.unpack(">HIQ",packet)
        tag = next(n for n,d in inventory.items() if d["address"]==address)
        return dict(pair=[source,tag],sequence=seq,rx_ticks=stamp)
