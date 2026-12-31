"""Matched-packet comparison and a separate TWR-CLOUD-Bern distance check."""
from collections import Counter
import hashlib
import json
import math
from statistics import median
from common.protocol import check
from radio.device import diagnostics
from network.packets import C, stream


def compare(measure,profile,seeds,channel):
    """One deterministic synthetic corpus. All algorithms see exactly the same draws."""
    cases = {
        "los":(1.,[]),
        "nlos":(0.,[(6.5,-.8)]),
        "echo":(1.,[(5.9,-.77)]),
        "multiple":(1.,[(6.25,-.72),(8.,.62)]),
        "near_cancel":(1.,[(5.093,-.98)]),
        "blocked":(.25,[(5.7,-.66),(6.8,-.52)]),
    }
    levels = [-16,-13,-10,-6,0,8,16,24]
    scores = {}
    for label,(direct,paths) in cases.items():
        by_mode = {mode:Counter() for mode in ("peak","lms","mmse","rake","hybrid")}
        for seed in seeds:
            for snr in levels:
                opts = dict(profile,channel_number=channel,mode="ray",direct=direct,snr_db=snr,
                            paths=[dict(length_m=d,gain=g) for d,g in paths],
                            **{name+"_seed":stream(seed,("a","b"),snr,name) for name in ("noise","payload","block")})
                times = set()
                accepted = set()
                for mode,s in by_mode.items():
                    row = measure.packet(5.,"los" if direct else "nlos",dict(opts,equalizer=mode))
                    if row["status"]=="ok":
                        accepted.add(mode)
                    s["fallback"] += int(row.get("fallback",False))
                    s["rescued"] += int(row.get("fallback",False) and row["status"]=="ok")
                    if row.get("fallback") and row["decoder_used"]=="rake":
                        s["rake_attempts"] += 1
                        s["rake_rescued"] += int(row["status"]=="ok")
                    s["packets"] += 1
                    s[("success",snr)] += int(row["status"]=="ok")
                    s["packet_ok"] += int(row["status"]=="ok")
                    s["bits"] += row.get("bits",0)
                    s["bit_errors"] += row.get("bit_errors",0)
                    s["decoded_packets"] += int("bits" in row)
                    s[row["status"]] += 1
                    times.add(row.get("first_ns"))
                    if row["status"]=="ok":
                        s["squared"] += (row["tof_ns"]*C-5.)**2
                check(("hybrid" in accepted)==bool(accepted & {"peak","mmse","rake"}),
                      "Hybrid acceptance disagrees with isolated receivers")
                check(len(times)==1,"Data decoder changed the ranging branch")
        scores[label] = {}
        for mode,s in by_mode.items():
            d = diagnostics(s)
            del d["by_leg"]
            d["crc"] = s["crc"]
            d["sync"] = s["sync"]
            d["received_by_snr"] = [s[("success",snr)] for snr in levels]
            d["rmse_m"] = math.sqrt(s["squared"]/s["ok"]) if s["ok"] else None
            scores[label][mode] = d
    return dict(channel=channel,seeds=seeds,snr_db=levels,cases=scores)


def bern(path,measure=None,profile=None,channel=5):
    """First iteration, up to ten ToFs per directed link. Never pool nested draws."""
    raw = path.read_bytes()
    doc = json.loads(raw)
    positions = doc["True Positions of Agents"]
    nodes = sorted(map(str,doc["Agents"]),key=int)
    check(len(set(nodes))==len(nodes)>=4 and set(nodes)==set(positions),"Node positions")
    train = set(nodes[::2])
    first = next(row for row in doc["Iterations"] if row["ID"]==1)
    samples = first["Ranging samples between Agents"]
    calibration,validation,models = [],[],[]
    counts = Counter()
    for pair,row in sorted(samples.items()):
        a,b = pair.split("-")
        check(a in positions and b in positions and a!=b,"Unknown pair")
        if (a in train)!=(b in train):
            counts["cross_split"] += 1
            continue
        group = "train" if a in train else "holdout"
        counts[group+"_links"] += 1
        times = row["10"] or []
        if not times:
            counts[group+"_empty"] += 1
            continue
        check(len(times)<=10 and all(math.isfinite(x) and x>0 for x in times),"Invalid ToF")
        counts[group+"_samples"] += len(times)
        truth = math.dist(*[[positions[k][j] for j in "xyz"] for k in (a,b)])/100.
        observed = median(times)*.299702547
        if a in train:
            calibration.append(observed-truth)
        else:
            validation.append(observed-truth)
            if measure:
                # A clean direct-path reference, since the JSON has no scene geometry.
                seed = stream(31,(a,b),0,"bern")
                o = dict(profile,channel_number=channel,mode="ray",direct=1.,paths=[],snr_db=24.,
                         payload_seed=seed,noise_seed=seed^3791,block_seed=seed^8549)
                r = measure.packet(truth,"los",o)
                if r["status"]=="ok":
                    models.append(r["tof_ns"]*C-observed)
    check(calibration and validation,"Need disjoint calibration and holdout links")
    bias = median(calibration)
    def describe(values):
        if not values:
            return None
        return dict(n=len(values),mae_m=sum(map(abs,values))/len(values),
                    rmse_m=math.sqrt(sum(x*x for x in values)/len(values)),
                    median_m=median(values),p95_abs_m=sorted(map(abs,values))[math.ceil(.95*len(values))-1])
    return dict(sha256=hashlib.sha256(raw).hexdigest(),counts=dict(counts),bias_m=bias,
                holdout_raw=describe(validation),holdout_corrected=describe([x-bias for x in validation]),
                direct_reference_minus_observed=describe(models),simulated_links=len(models))
