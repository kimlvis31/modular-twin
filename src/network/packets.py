"""Physical job dispatch, shared counters and synthetic path fixtures."""
import math

from common.protocol import check, digest
from radio.propagation import link

C = .299792458  # m/ns
AIR = 131283  # ceil(262144 / 1.9968 GHz) ns for HPRF, 32 bytes


def stream(seed, pair, t, name):
    return int(digest([seed,sorted(pair),t,name])[:8],16)


def path(world, cfg, seed, tx, rx, t, mode):
    points,boxes = world.at(t)
    a,b = points[tx],points[rx]
    arrival = t+round(math.dist(a,b)/C)
    b = world.at(arrival)[0][rx]
    owners = getattr(world,"owners",{})
    endpoints = (owners.get(tx,tx),owners.get(rx,rx))
    obstacles = {k:v for k,v in boxes.items() if k not in endpoints}
    if hasattr(getattr(world,"timeline",None),"obstacles"):
        obstacles.update(world.timeline.obstacles(a,b))
    hidden,rf = link(a,b,obstacles,cfg["propagation"],seed,sorted((tx,rx)),world.start_s*10**9+t)
    channel = ("nlos" if hidden else "los") if mode=="auto" else mode
    if mode in ("los","nlos") and cfg["propagation"]["mode"]=="ray":
        rf["direct"] = float(mode=="los")
        relative = rf["direct"]**2+sum(p["gain"]**2 for p in rf["paths"])
        rf["loss_db"] = rf["shadow_db"]-10*math.log10(max(relative,1e-20))
    return a,b,hidden,rf,channel


def account(stats,item):
    """Count only the legs that the serial MAC actually admitted."""
    for leg in item["legs"]:
        name,status = leg["name"],leg["status"]
        if leg.get("fallback"):
            stats["fallback"] += 1
            stats["rescued"] += int(status=="ok")
            if leg["decoder_used"]=="rake":
                stats["rake_attempts"] += 1
                stats["rake_rescued"] += int(status=="ok")
        stats["packets"] += 1
        if leg.get("crc_checked"):
            stats["crc_checked"] += 1
            stats["crc_passed"] += int(leg["crc_ok"])
        stats[name] += 1
        stats[name+"_fail"] += int(status!="ok")
        stats["packet_ok"] += int(status=="ok")
        stats["bits"] += leg.get("bits",0)
        stats["bit_errors"] += leg.get("bit_errors",0)
        stats["decoded_packets"] += int("bits" in leg)
        if status=="below_threshold":
            stats[status] += 1


def drive(streams,measure):
    """Advance each independent condition to its next confirmed radio operation."""
    live = dict(enumerate(streams))
    answers = [None]*len(streams)
    while live:
        traces,receives = {},{}
        for i,stream in list(live.items()):
            try:
                kind,job = stream.send(answers[i])
            except StopIteration as done:
                answers[i] = done.value
                del live[i]
                continue
            (traces if kind=="trace" else receives)[i] = job
        if traces:
            tracer = measure.tracer
            jobs = list(traces.values())
            values = (tracer.many(jobs) if hasattr(tracer,"many")
                      else [tracer.trace(*job) for job in jobs])
            for i,value in zip(traces,values,strict=True):
                answers[i] = value
        if receives:
            jobs = [job for group in receives.values() for job in group]
            batch = getattr(measure,"packets",None)
            results = batch(jobs) if callable(batch) else [measure.packet(*job) for job in jobs]
            check(len(results)==len(jobs),"Incomplete receiver batch")
            offset = 0
            for i,group in receives.items():
                answers[i] = results[offset:offset+len(group)]
                offset += len(group)
    return answers
