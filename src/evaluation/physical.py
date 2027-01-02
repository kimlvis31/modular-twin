"""Read-only physical diagnostics. Never loaded by the device or control programs."""
import argparse
from collections import Counter
from contextlib import closing
import json
import math

from common.protocol import check,digest
from storage.journal import read_db,read_header,unpack


def commands(step,active,history):
    """Track route-clock response separately from displacement of the vehicle."""
    state = step.get("actuation")
    if not state:
        return
    rows = {}
    for p in step["poses"]:
        if "speed_scale" in p:
            rows.setdefault(p["body_id"],[]).append(p)
    for command in state["applied"]:
        key = command["body"]
        record = active.get(key)
        if record is None:
            continue
        if command["brake"] and record["applied_ns"] is None:
            record["applied_ns"] = command["effective_ns"]
        if not command["brake"] and record["released_ns"] is None:
            record["released_ns"] = command["effective_ns"]
        track = rows[key]
        for p,q in zip(track,track[1:]):
            distance = math.dist(p["p_m"],q["p_m"])
            now = q["time_ns"]
            if not command["brake"]:
                if distance>1e-8:
                    record["moving_again_ns"] = now
                    del active[key]
                    break
                continue
            if record["route_stopped_ns"] is None:
                record["travel_m"] += distance
                if q["speed_scale"]<p["speed_scale"] and record["ramp_start_ns"] is None:
                    record["ramp_start_ns"] = now
                if q["speed_scale"]==0:
                    record["route_stopped_ns"] = now
                    record["held"] = q["held"]
            if record["route_stopped_ns"] is not None and distance<=1e-8:
                record.setdefault("stationary_sample_ns",now)
    for command in state["issued"]:
        key = command["body"]
        if command["brake"] and (key not in active or active[key]["released_ns"] is not None):
            active[key] = dict(body=key,issued_ns=step["t1_ns"],effective_ns=command["effective_ns"],
                               applied_ns=None,ramp_start_ns=None,route_stopped_ns=None,
                               released_ns=None,moving_again_ns=None,travel_m=0.)
            history.append(active[key])


def inspect(path,tx_id=None,receiver=None):
    result = dict(minimum=None,contact_samples=0,braking=[],conditions={},steps=0)
    active = {}
    with closing(read_db(path)) as db:
        header,end = read_header(db)
        manifest = header["manifest"]
        result["complete"] = end is not None
        result["profile"] = manifest["config"].get("fidelity")
        for k,blob,h in db.execute("SELECT k,payload,checksum FROM steps ORDER BY k"):
            step = unpack(blob)
            check(k==step["step_id"]==result["steps"] and digest(step)==h,"Invalid step")
            result["steps"] += 1
            commands(step,active,result["braking"])
            physical = step.get("physical_evidence")
            if physical:
                result["contact_samples"] += len(physical["contacts"])
                p = physical["minimum"]
                if result["minimum"] is None or p["clearance_m"]<result["minimum"]["clearance_m"]:
                    result["minimum"] = p
            for label,data in step["results"].items():
                counts = result["conditions"].setdefault(label,Counter())
                for attempt in data.get("attempts",[]):
                    for leg in attempt.get("legs",[]):
                        counts[leg["status"]] += 1
                        counts["crc_checked"] += int(leg.get("crc_checked",False))
                        counts["captured"] += int("iq" in leg)
                        if tx_id is not None and tx_id==leg.get("tx_id") and receiver in (None,leg["rx"]):
                            # Do not dump base64 arrays to a terminal.
                            item = {key:value for key,value in leg.items() if key!="iq"}
                            if "iq" in leg:
                                item["iq_samples"] = sizes(leg["iq"])
                            result.setdefault("matches",[]).append(dict(condition=label,step=k,leg=item))
    return result


def sizes(iq):
    import base64
    counts = {}
    for key in ("tx","filter","rx"):
        check(key in iq,"Missing I/Q component")
        length = len(base64.b64decode(iq[key],validate=True))
        check(length>0 and length%16==0,"Bad complex double payload")
        counts[key] = length//16
    return counts


def material_report(path):
    """Resolve the recorded assignments with the matching Sionna installation."""
    import sionna.rt as rt
    from sionna.rt.radio_materials.itu import ITU_MATERIALS_PROPERTIES,itu_material

    with closing(read_db(path)) as db:
        header,_ = read_header(db)
    m = header["manifest"]
    runtime = m["runtime"]["rt"]
    check(runtime["sionna"]==rt.__version__,"Material report requires the recorded Sionna version")
    audit = runtime["inputs"].get("physical")
    check(audit is not None,"No detailed scene audit")
    settings = m["config"]["rt_events"]
    frequencies = settings["frequency_plan"]["frequencies_hz"]
    materials = {}
    for key,(kind,thickness) in audit["material_layers_m"].items():
        if kind=="proxy":
            model = dict(source="Assumed body, no measured frequency dependence",
                         properties=[[f,35.,4.] for f in frequencies])
        else:
            model = dict(source="Sionna ITU-R P.2040",valid_ghz=list(ITU_MATERIALS_PROPERTIES[kind]),
                         properties=[[f,*map(float,itu_material(kind,f))] for f in frequencies])
        materials[key] = dict(model,kind=kind,thickness_m=thickness,
                              scattering=.2 if settings["diffuse"] else 0.)
    return dict(columns=["frequency_hz","relative_permittivity","conductivity_s_per_m"],
                materials=materials,assumptions=audit["assumptions"],
                mounts=audit["mount_checks"],static=audit["static"])


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("record")
    p.add_argument("--tx-id")
    p.add_argument("--rx")
    p.add_argument("--materials",action="store_true",help="Resolve RF properties in .venv-rt")
    args = p.parse_args()
    result = material_report(args.record) if args.materials else inspect(args.record,args.tx_id,args.rx)
    print(json.dumps(result,indent=2))
