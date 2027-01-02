"""Searchable event index over the authoritative, checksummed step payload."""
from common.protocol import check, digest


def create(db):
    db.execute("""CREATE TABLE radio_events(
        k INTEGER, condition TEXT, id TEXT, parent TEXT, ns INTEGER, device TEXT,
        kind TEXT, status TEXT, checksum TEXT, PRIMARY KEY(condition,id)) WITHOUT ROWID""")
    db.execute("CREATE INDEX event_clock ON radio_events(k,condition,ns)")
    db.execute("CREATE INDEX device_clock ON radio_events(device,ns)")
    for view,kind in (("wifi_events","wifi"),("computer_events","dispatch"),
                      ("vehicle_commands","actuation"),("published_events","publication"),("tx_events","tx"),("rx_events","rx"),("propagation_paths","path"),
                      ("device_states","state"),("firmware_events","firmware"),
                      ("serial_events","serial"),("server_events","server"),("energy_events","energy")):
        db.execute(f"CREATE VIEW {view} AS SELECT * FROM radio_events WHERE kind='{kind}'")


def rows(step):
    for label,data in step["results"].items():
        def entry(key,parent,time,name,kind,status,payload):
            return (step["step_id"],label,key,parent,time,name,kind,status,digest(payload))
        for evt in data.get("system_events",[]):
            yield entry(evt["id"],evt["parent"],evt["ns"],evt["device"],evt["kind"],evt.get("status"),evt)
        tx = {}
        for e in data["events"]:
            if e["kind"]=="tx":
                tx[e["id"]] = e
            yield entry(e["id"],e["parent"],e["ns"],e["device"],e["kind"],
                        e.get("status",e.get("state",e.get("interrupt"))),e)
        for a in data["attempts"]:
            for leg in a["legs"]:
                parent = leg["tx_id"]
                check(tx[parent]["ns"]==leg["tx_ns"] and tx[parent]["device"]==leg["tx"]
                      and tx[parent]["payload"]==leg["payload"],"TX evidence mismatch")
                if leg["status"]=="ok":
                    check(leg["crc_checked"] and leg["crc_ok"],"Missing CRC evidence")
                yield entry(parent+"/"+leg["rx"],parent,leg["tx_ns"],leg["rx"],"path",leg["status"],leg)
        for s in data["serial"]:
            yield entry(s["id"],s["parent"],s["done_ns"],s["device"],"serial",s["status"],s)
        for f in data["server_frames"]:
            yield entry(f["serial_id"]+"/read",f["serial_id"],f["available_ns"],f["source"],"server","ok",f)
        for name,e in data["devices"].items():
            yield entry(f'energy/{step["step_id"]}/{name}',None,step["t1_ns"],name,"energy",None,e)


def verify(db,step):
    got = db.execute("SELECT * FROM radio_events WHERE k=?",(step["step_id"],))
    check(sorted(got)==sorted(rows(step)),"Radio event index mismatch")
