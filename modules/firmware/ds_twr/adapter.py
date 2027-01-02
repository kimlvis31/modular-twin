"""A provisioned tag listen calendar. The controller addresses only wired hosts."""
import struct


class Adapter:
    def __init__(self):
        self.state = {}

    def initial_requests(self,pairs):
        return [(p,"bootstrap",0,0,15000000,1) for p in pairs]

    def build_schedule(self,clock,inventory,requests,options):
        """Expand fixed requests using the same admission and command rules as live execution."""
        return self.plan(clock,inventory,requests,options)

    def dependencies(self,plan,calendar):
        # The ready interrupt resets all endpoint state in this deployment.
        return {n:{} for n in plan["devices"]}

    def plan(self,clock,inventory,requests,options):
        now,end,k = clock
        anchors = sorted(n for n,x in inventory.items() if x["role"]=="anchor")
        tags = sorted(n for n,x in inventory.items() if x["role"]=="tag")
        slots = options["slots"]
        width = options.get("slot_ns",1000000)
        if width<1000000 or (slots+1)*width>end-now:
            raise ValueError("Invalid reference firmware reservation width")
        result = []
        # Tags do not know which anchors were granted. Each wakes on its own calendar.
        for i in range(slots):
            at = now+(i+1)*width
            tag = tags[(k*slots+i)%len(tags)]
            devices = {tag:{}}
            item = dict(id=f"w{k}s{i}",begin=at-50000,end=at+width-50000,devices=devices)
            eligible = [x for x in requests if x[0][1]==tag and x[2]<=at<x[3]]
            if eligible:
                pair,qid,*_ = min(eligible,key=lambda x:(-x[4],self.state.get(x[0][0]+"/"+tag,-1),
                                                        (anchors.index(x[0][0])-i)%len(anchors),x[0]))
                anchor = pair[0]
                devices[anchor] = {}
                self.state[anchor+"/"+tag] = at
                item.update(pair=pair,request_id=qid,commands={anchor:struct.pack(">BH",k%256,inventory[tag]["address"])})
                requests.remove(next(x for x in eligible if x[1]==qid and x[0]==pair))
            result.append(item)
        return result

    def read(self,source,packet,inventory):
        address,distance = struct.unpack(">Hf",packet)
        peer = next(n for n,spec in inventory.items() if spec["address"]==address)
        return dict(pair=[source,peer],range_m=distance)
