"""Reconstruct the executed route from the truck samples in committed windows."""
from bisect import bisect_left
from copy import deepcopy
import math

from common.protocol import check, digest
from environments.warehouse.hour import pose_at
from storage.journal import unpack


def executed(db, scene, cfg, count):
    source = deepcopy(scene["schedule"])
    names = scene["actor_ids"]
    inverse = {v:k for k,v in names.items()}
    begin = cfg["start_s"]
    frames = {key:[] for key in source["tracks"]}
    clocks = {key:[] for key in frames}
    for index,(k,blob,checksum) in enumerate(db.execute(
            "SELECT k,samples,checksum FROM live_motion WHERE k<? ORDER BY k",(count,))):
        samples = unpack(blob)
        check(index==k and digest(samples)==checksum,"Damaged Interactive motion")
        for tick,name,x,y,w,z,h,clock in samples:
            key = inverse[name]
            track = frames[key]
            check(tick==len(track) and (not track or clocks[key][-1]<=clock),"Broken route clock")
            angle = math.degrees(2*math.atan2(z,w))
            ref = track[-1][3] if track else pose_at(source["tracks"][key],clock)[2]
            track.append([begin+tick/60,x,y,ref+math.remainder(angle-ref,360),h])
            clocks[key].append(clock)
    check(all(len(v)==count*(60//cfg["rate_hz"])+1 for v in frames.values()),"Missing motion ticks")
    end = begin+count/cfg["rate_hz"]

    def actual(key,t):
        if t is None or t<=begin or key not in clocks:
            return t
        a = clocks[key]
        i = bisect_left(a,t)
        if i==len(a):
            return end+(t-a[-1])
        return begin+(i-1+(t-a[i-1])/(a[i]-a[i-1]))/60

    # Event times and the knots of each load follow the responsible truck.
    legs = {}
    for e in source["events"]:
        if e["leg"]=="pick":
            continue
        key = e["truck"]
        legs.setdefault(str(e["cargo"]),[]).append((e["picked_s"],key))
        for field in ("start_s","present_s","picked_s","dropped_s","cleared_s","returned_s"):
            if field in e:
                e[field] = actual(key,e[field])
    for key,(knots,first,last) in source["load_tracks"].items():
        owners = sorted(legs[key])
        for p in knots:
            truck = next((n for t,n in reversed(owners) if p[0]>=t),owners[0][1])
            p[0] = actual(truck,p[0])
        source["load_tracks"][key] = [knots,actual(owners[0][1],first),actual(owners[-1][1],last)]
    source["tracks"] = frames
    source["live_interval"] = [begin,end]
    return source
