"""Time intervals are half-open. All timestamps here are run-relative nanoseconds."""
from collections import defaultdict
from dataclasses import dataclass
from math import isfinite

from common.protocol import check

NS = 10**9


@dataclass(frozen=True)
class Rules:
    enter_m: float
    exit_m: float
    minimum_ns: int = 0
    lead_ns: int = 0

    def __post_init__(self):
        for v in (self.enter_m,self.exit_m):
            check(type(v) in (int,float) and isfinite(v),"Expected finite distances")
        check(0<=self.enter_m<=self.exit_m,"Expected 0 <= entry <= exit in metres")
        for v in (self.minimum_ns,self.lead_ns):
            check(type(v) is int and v>=0,"Expected nonnegative nanoseconds")


def ratio(n,d):
    return n/d if d else None


def risk_rows(rows,owners):
    """Reduce four anchors to one decision per truck and worker. Silence is unknown."""
    states = {}
    for row in rows:
        a,b = row["pair"]
        key = owners[a]+"/"+owners[b]
        level = row["risk"] if not row.get("stale") else "unknown"
        if level=="high" or (level=="low" and key not in states):
            states[key] = level
    return states


class Intervals:
    """Track both arms of a hysteresis threshold. A missing sparse key is beyond exit."""
    def __init__(self,rules):
        self.rules = rules
        self.open = {}
        self.items = defaultdict(list)
        self.last = None
        self.max_stride = 0

    def sample(self,t,hits):
        check(t==0 if self.last is None else t>self.last,"Unordered ground truth")
        if self.last is not None:
            self.max_stride = max(self.max_stride,t-self.last)
        for key in list(self.open):
            if key not in hits or hits[key]["clearance_m"]>self.rules.exit_m:
                self.close(key,t,False)
        for key,r in hits.items():
            gap = r["clearance_m"]
            if key not in self.open and gap<=self.rules.enter_m:
                self.open[key] = dict(pair=key,start_ns=t,left=t==0,contact_ns=None,
                                      minimum_m=gap,nearest_ns=t,witness=r)
            item = self.open.get(key)
            if item is not None:
                if gap<item["minimum_m"]:
                    item.update(minimum_m=gap,nearest_ns=t,witness=r)
                if gap==0 and item["contact_ns"] is None:
                    item["contact_ns"] = t
        self.last = t

    def close(self,key,end,right):
        item = self.open.pop(key)
        item.update(end_ns=end,right=right)
        if end-item["start_ns"]>=self.rules.minimum_ns or item["contact_ns"] is not None:
            self.items[key].append(item)

    def finish(self,end):
        check(self.last is not None and self.last<end,"Invalid final boundary")
        self.max_stride = max(self.max_stride,end-self.last)
        for key in list(self.open):
            self.close(key,end,True)
        return self.items


class Risk:
    def __init__(self,pairs):
        self.pairs = set(pairs)
        self.high = defaultdict(list)
        self.known = defaultdict(list)
        self.end = 0

    @staticmethod
    def extend(intervals,a,b):
        if intervals and intervals[-1][1]==a:
            intervals[-1][1] = b
        else:
            intervals.append([a,b])

    def update(self,start,end,states):
        check(self.end==start<end,"Non-contiguous decision stream")
        self.end = end
        for pair,state in states.items():
            check(pair in self.pairs,"Unexpected body pair")
            if state in ("low","high"):
                self.extend(self.known[pair],start,end)
            if state=="high":
                self.extend(self.high[pair],start,end)

    def score(self,items,lead_ns):
        check(set(items)<=self.pairs,"Unmapped ground truth")
        episodes,alarms = [],[]
        exposure = len(self.pairs)*self.end
        known = sum(b-a for spans in self.known.values() for a,b in spans)
        danger = 0
        for pair in sorted(self.pairs):
            high = self.high[pair]
            used = set()
            for item in items.get(pair,()):
                e = dict(item)
                episodes.append(e)
                a,b = e["start_ns"],e["end_ns"]
                danger += b-a
                valid = sum(max(0,min(b,y)-max(a,x)) for x,y in self.known[pair])
                e.update(known_ns=valid,alarm_ns=None,lead_ns=None)
                candidates = [(i,x) for i,(x,y) in enumerate(high) if i not in used
                              and x<b and y>max(0,a-lead_ns)]
                if candidates:
                    i,x = candidates[0]
                    used.add(i)
                    e.update(alarm_ns=x,lead_ns=a-x)
                if e["left"] or e["right"]:
                    e["outcome"] = "censored"
                elif e["alarm_ns"] is not None:
                    e["outcome"] = "late" if e["lead_ns"]<0 else "detected"
                else:
                    e["outcome"] = "missed" if valid else "unknown"
            for i,(x,y) in enumerate(high):
                alarms.append(dict(pair=pair,start_ns=x,end_ns=y,matched=i in used))
        eligible = [e for e in episodes if e["outcome"]!="censored"]
        detections = [e for e in eligible if e["alarm_ns"] is not None]
        false = sum(not a["matched"] for a in alarms)
        safe = exposure-danger
        counts = dict(episodes=len(episodes),eligible=len(eligible),censored=len(episodes)-len(eligible),
            contacts=sum(e["contact_ns"] is not None for e in episodes),
            detected=len(detections),late=sum(e["outcome"]=="late" for e in eligible),
            unknown_episodes=sum(e["outcome"]=="unknown" for e in eligible),
            missed=sum(e["outcome"]=="missed" for e in eligible),
            undetected=len(eligible)-len(detections),alarm_count=len(alarms),false_alarms=false,
            known_pair_ns=known,total_pair_ns=exposure,safe_pair_ns=safe,
            recall=ratio(len(detections),len(eligible)),
            on_time_recall=ratio(sum(e["outcome"]=="detected" for e in eligible),len(eligible)),
            min_episode_gap_m=min((e["minimum_m"] for e in episodes),default=None),
            precision=ratio(len(detections),len(detections)+false),
            mean_lead_ns=ratio(sum(e["lead_ns"] for e in detections),len(detections)),
            unknown_fraction=ratio(exposure-known,exposure),
            false_per_safe_pair_hour=ratio(false*3600*NS,safe))
        episodes.sort(key=lambda e:(e["start_ns"],e["pair"]))
        return counts,episodes,alarms
