"""Evaluator-only accumulators on every decision boundary, including silent intervals."""
import math


def evaluate(data,pair,now,end,d,truth,limit):
    s = data.setdefault("counts",{})
    def add(k,value=1):
        s[k] = s.get(k,0)+value
    state = data.setdefault("links",{}).setdefault("/".join(pair),dict(gap=0))
    add("samples")
    valid = d["range_m"] is not None
    add("available",int(valid))
    state["gap"] = 0 if valid else state["gap"]+end-now
    s["max_gap_ns"] = max(state["gap"],s.get("max_gap_ns",0))
    if d["age_ns"] is not None:
        add("known_age")
        add("age_ns",d["age_ns"])
        bins = data.setdefault("age_ms",{})
        # Upper edges in ms. Keep <=1 ms resolution through 1024 ms,
        # then double the bin width per octave even during a day-long outage.
        ms = (d["age_ns"]+999999)//1000000
        width = 1<<max(0,(ms-1).bit_length()-10)
        key = str(((ms+width-1)//width)*width)
        bins[key] = bins.get(key,0)+1
    tracks = d["states"]
    if tracks and tracks[0]["valid"] and tracks[0]["frame_id"]=="radial_"+pair[0]:
        add("estimated")
        add("squared",(tracks[0]["p_m"][0]-truth)**2)
    high = d["risk"]=="high"
    danger = truth<limit
    add("unknown",int(d["risk"]=="unknown"))
    add("safe",int(not danger))
    add("false_high",int(high and not danger))
    if not high:
        state.pop("alarm",None)
    else:
        state.setdefault("alarm",now)
    if danger:
        if "onset" not in state:
            state.update(onset=now,detected=False)
            add("episodes")
        if high and not state["detected"]:
            state["detected"] = True
            lead = state["onset"]-state["alarm"]
            add("detected")
            add("lead_ns",lead)
            add("late",int(lead<0))
    else:
        state.pop("onset",None)


def summary(data,stats,energy,elapsed):
    s = data["counts"]
    def ratio(k,n="samples"):
        return s.get(k,0)/s[n] if s.get(n) else None
    rank = math.ceil(.95*s.get("known_age",0))
    p95 = None
    for age,n in sorted(data.get("age_ms",{}).items(),key=lambda v:int(v[0])):
        rank -= n
        if rank<=0:
            p95 = int(age)
            break
    missed = s.get("episodes",0)-s.get("detected",0)
    return dict(samples=s["samples"],availability=ratio("available"),age_coverage=ratio("known_age"),
                mean_aoi_ns=ratio("age_ns","known_age"),p95_aoi_ms=p95,
                max_outage_ns=s["max_gap_ns"],tracking_coverage=ratio("estimated"),
                radial_rmse_m=math.sqrt(ratio("squared","estimated")) if s.get("estimated") else None,
                episodes=s.get("episodes",0),missed=missed,miss_rate=missed/s["episodes"] if s.get("episodes") else None,
                late=s.get("late",0),mean_lead_ns=ratio("lead_ns","detected"),
                false_alarm_rate=ratio("false_high","safe"),unknown_rate=ratio("unknown"),
                success_rate=stats["ok"]/stats["attempts"] if stats["attempts"] else None,
                mj_per_success=energy/stats["ok"] if stats["ok"] else None,mj_per_hour=energy*3.6e12/elapsed)
