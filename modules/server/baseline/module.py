"""One application for the entire site. No world or RF inputs."""
import json
import struct


class Module:
    def start(self,cfg):
        self.cfg = cfg
        self.state = dict(latest={},fresh={},last={},stops={})

    def handle(self,event):
        s,c = self.state,self.cfg
        if event["kind"]=="wifi":
            frame = json.loads(event["payload"])
            source = frame["source"]
            if source not in c["hosts"][event["source"]]:
                return
            data = frame["data"]
            frame["available_ns"] = event["ns"]
            yield {"op":"frame","frame":frame}
            if "range_m" in data:
                key = "/".join(data["pair"])
                obs = dict(obs_id="o"+frame["serial_id"],exchange_id=frame["exchange_id"],
                           pair=data["pair"],measured_ns=frame["measured_ns"],completed_ns=frame["done_ns"],
                           available_ns=event["ns"],range_m=data["range_m"],status="ok")
                if key not in s["latest"] or s["latest"][key]["measured_ns"]<=obs["measured_ns"]:
                    s["latest"][key] = obs
                s["fresh"].setdefault(key,[]).append(obs["obs_id"])
                yield {"op":"observation","value":obs}
        elif event["kind"]=="tick":
            now,k = event["ns"],event["step"]
            timing = c["timing"]
            decisions = []
            for host,anchors in c["hosts"].items():
                brake = False
                for idx,a in enumerate(anchors):
                    grants = bytearray()
                    for tag in c["tags"]:
                        key = a+"/"+tag
                        row = s["latest"].get(key)
                        age = now-row["measured_ns"] if row else None
                        valid = row is not None and age<=timing["valid_ns"]
                        distance = row["range_m"] if valid else None
                        risk = ("high" if distance<c["threshold_m"] else "low") if valid else "unknown"
                        brake |= risk=="high" and age+c["window_ns"]<=timing["valid_ns"]
                        if not c["period"]:
                            ready = k+1-s["last"].get(key,0)>=timing["periods"][risk]
                            if ready:
                                s["last"][key] = k+1
                            grants.append((3 if risk=="high" else 2 if risk=="unknown" else 1) if ready else 0)
                        if not row:
                            continue
                        uid = f"e{now}-{row['obs_id']}"
                        track = dict(estimate_id=uid,object_id=tag,basis_ns=row["measured_ns"],produced_ns=now,
                                     frame_id="radial_"+a,valid=valid,p_m=[distance,0.,0.] if valid else None,v_mps=None)
                        flag = dict(risk_id=f"r{now}",body_pair=[host,tag],estimate_ids=[uid],evaluated_ns=now,
                                    valid_until_ns=row["measured_ns"]+timing["valid_ns"],level=risk)
                        decisions.append(dict(pair=[a,tag],risk=risk,age_ns=age,stale=not valid,
                            range_m=distance,received=s["fresh"].pop(key,[]),states=[track],risks=[flag],requests=[]))
                    if any(grants):
                        yield dict(op="send",target=host,payload=b"G"+struct.pack(">IB",k+1,idx)+grants)
                if c["brake"] and s["stops"].get(host,False)!=brake:
                    s["stops"][host] = brake
                    yield dict(op="send",target=host,payload=b"B"+bytes([brake]))
            yield dict(op="publish",topic="links",value=decisions)
