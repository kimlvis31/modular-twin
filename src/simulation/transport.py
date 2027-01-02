"""Deterministic, packet-level links. All times are integer simulation nanoseconds."""
from common.protocol import check,digest


def span(bits,bps):
    return (bits*10**9+bps-1)//bps


class Ports:
    def __init__(self,cfg,links):
        self.links = links
        self.serial = cfg["serial_port"]
        self.params = p = cfg["system"]["wired"]
        self.state = dict(buses={},opened={})
        check(all(type(p[k]) is int and p[k]>0 for k in
                  ("frame_ns","usb_bps","packet_bytes","buffer_bytes","data_bits","stop_bits")),
              "Invalid wired parameters")
        check(p["parity"] in ("none","odd","even") and p["data_bits"] in range(5,10)
              and p["stop_bits"] in (1,2) and p["packet_bytes"]<=64 and
              all(type(p[k]) is int and p[k]>=0 for k in ("enumeration_ns","bridge_ns")),
              "Invalid framing or enumeration")
        self.bits = 1+p["data_bits"]+p["stop_bits"]+(p["parity"]!="none")

    def open(self,n,device,host,at=0):
        link = self.links[n]
        usb = link["bus"]=="usb"
        status = "ok"
        if not link["connected"] or link["host"] in self.serial.get("disconnected",[]):
            status = "disconnected"
        elif not host or not device:
            status = "uninitialized"
        elif host!=device:
            status = "configuration_mismatch"
        self.state["opened"][n] = [status,at+(self.params["enumeration_ns"] if usb else 0)]

    def reserve(self,bus,at,length,count,limit):
        slots = self.state["buses"].setdefault(bus,[])
        # A downlink can be reserved ahead of an uplink on the same hub.
        start = at
        if count+sum(x[2] for x in slots if x[1]>at and x[0]<=at)>limit:
            return None
        for left,right,_ in slots:
            if start+length<=left:
                break
            if start<right:
                start = right
        end = start+length
        slots.append([start,end,count])
        slots.sort()
        return end

    def prune(self,now):
        for slots in self.state["buses"].values():
            slots[:] = [s for s in slots if s[1]>now]

    def transfer(self,n,direction,now,data):
        check(type(data) is bytes and data and direction in ("up","down"),"Invalid wire transfer")
        link,p = self.links[n],self.params
        status,ready = self.state["opened"][n]
        outages = link.get("offline",[])
        if status=="ok" and any(a<=now<b for a,b in outages):
            status = "disconnected"
        if link["bus"]=="usb":
            for _,end in outages:
                if end<=now:
                    ready = max(ready,end+p["enumeration_ns"])
        if status=="ok" and now<ready:
            status = "enumerating"
        record = dict(host=link["host"],device=n,endpoint=link["endpoint"],port=link["port"],
                      direction=direction,ns=now,status=status,chunks=[],done_ns=now)
        if status!="ok":
            return record
        port = link["port"]
        path = {"uart":["uart"],"J20":["usb"],"J9":["uart","bridge","usb"]}[port]
        if direction=="down":
            path=path[::-1]
        at = now
        stages = record["stages"] = []
        for kind in path:
            if kind=="uart":
                step = self.serial["chunk"]
                limit = self.serial["buffer"]
                bus = n+"/"+direction
            elif kind=="usb":
                step = p["packet_bytes"]
                limit = p["buffer_bytes"]
                bus = link["host"]+"/hub"
                at = ((at+p["frame_ns"]-1)//p["frame_ns"])*p["frame_ns"]
            else:
                at += p["bridge_ns"]
                stages.append([kind,at])
                continue
            if len(data)>limit:
                record.update(status="overflow",done_ns=at)
                return record
            chunks = []
            for offset in range(0,len(data),step):
                block = data[offset:offset+step]
                length = (span(len(block)*self.bits,self.serial["baud"]) if kind=="uart"
                          else span(8*len(block),p["usb_bps"]))
                finish = self.reserve(bus,at,length,len(block),limit)
                if finish is None:
                    record.update(status="overflow",done_ns=at)
                    return record
                at = finish
                chunks.append([at,block.hex()])
            stages.append([kind,at])
        if any(now<a<at for a,_ in outages):
            record.update(status="disconnected",done_ns=min(a for a,_ in outages if now<a<at))
            return record
        record.update(chunks=chunks,done_ns=at)
        return record

    @staticmethod
    def receive(record):
        return b"".join(bytes.fromhex(block) for _,block in record["chunks"])


class WiFi:
    """Shared half-duplex airtime, no application retries or inferred delivery."""
    def __init__(self,cfg,seed):
        self.p = p = cfg["system"]["wifi"]
        self.seed = seed
        self.state = dict(queue=[],sequence=0)
        check(all(type(p[k]) is int and p[k]>0 for k in ("bps","mtu","capacity")) and
              all(type(p[k]) is int and p[k]>=0 for k in ("latency_ns","jitter_ns")) and
              0<=p["loss"]<=1,"Invalid Wi-Fi settings")
        for begin,end in p["offline"]:
            check(type(begin) is type(end) is int and 0<=begin<end,"Invalid outage")

    def send(self,now,source,target,data):
        check(type(data) is bytes and data,"Expected nonempty Wi-Fi bytes")
        q,p = self.state["queue"],self.p
        self.state["sequence"] += 1
        seq = self.state["sequence"]
        q[:] = [end for end in q if end>now]
        value = dict(seq=seq,source=source,target=target,ns=now,payload=data.hex(),status="ok",done_ns=now)
        if len(data)>p["mtu"]:
            value["status"] = "mtu"
        elif len(q)>=p["capacity"]:
            value["status"] = "overflow"
        elif any(a<=now<b for a,b in p["offline"]):
            value["status"] = "disconnected"
        else:
            start = q[-1] if q else now
            end = start+span(len(data)*8,p["bps"])
            q.append(end)
            bits = int(digest([self.seed,"wifi",seq])[:24],16)
            value.update(start_ns=start,finish_ns=end,
                         done_ns=end+p["latency_ns"]+(bits>>64)%(p["jitter_ns"]+1))
            if any(start<b and end>a for a,b in p["offline"]):
                value["status"] = "disconnected"
            elif (bits & ((1<<64)-1)) < p["loss"]*(1<<64):
                value["status"] = "lost"
        return value
