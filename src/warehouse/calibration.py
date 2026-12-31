"""Fit isolated path losses from paired, channel-specific DWM3001CDK measurements."""
import csv
import math
from collections import defaultdict
from statistics import median
from twin_wire import check
from warehouse.device import FREQUENCIES
from warehouse.propagation import reflection


def fit(path,cfg):
    """Baseline and test are isolated path powers in dBm, not packet RSSI sums."""
    radio = cfg["propagation"]
    groups = defaultdict(lambda: {"calibration":[],"holdout":[]})
    runs,seen = {},set()
    with path.open(encoding="utf-8-sig",newline="") as f:
        for row in csv.DictReader(f):
            run,split,channel = row["run"],row["split"],int(row["channel"])
            key = run,row["sample"]
            check(run and key[1] and key not in seen and split in ("calibration","holdout")
                  and runs.setdefault(run,split)==split,"Duplicate sample or split leakage")
            seen.add(key)
            check(row["board"]=="DWM3001CDK" and channel==cfg["device"]["channel"],"Hardware mismatch")
            kind,name = row["kind"],row["material"]
            raw = float(row["reference_dbm"])-float(row["test_dbm"])
            check(math.isfinite(raw),"Invalid path powers")
            if kind=="reflection":
                theta = float(row["incidence_deg"])
                check(0<=theta<90 and name in radio["materials"],"Unknown reflector or angle")
                amplitude = abs(reflection(radio["materials"][name],math.cos(math.radians(theta)),
                                           FREQUENCIES[channel]))
                check(amplitude>0,"No modeled reflection")
                baseline = -20*math.log10(amplitude)
            else:
                check(kind=="obstruction" and name in radio["obstruction_db"],"Unknown obstruction")
                baseline = radio["obstruction_db"][name]
            groups[kind,name][split].append((raw,baseline))
    check(groups,"No measurements")
    result = dict(channel=cfg["device"]["channel"],obstruction_db={},reflection_extra_db={},report={})
    for (kind,name),g in groups.items():
        train,test = g["calibration"],g["holdout"]
        check(train and test,"Every material needs independent calibration and holdout runs")
        if kind=="obstruction":
            parameter = max(0.,median(obs for obs,_ in train))
            check(parameter<=120,"Obstruction loss out of range")
            result["obstruction_db"][name] = parameter
        else:
            parameter = max(0.,median(obs-base for obs,base in train))
            check(parameter<=120,"Reflection correction out of range")
            result["reflection_extra_db"][name] = parameter
        def mae(after):
            errors = []
            for obs,base in test:
                value = parameter if kind=="obstruction" else base+parameter
                errors.append(abs(obs-(value if after else base)))
            return sum(errors)/len(errors)
        result["report"][kind+"/"+name] = dict(calibration=len(train),holdout=len(test),
                                               before_mae_db=mae(False),after_mae_db=mae(True))
    return result
