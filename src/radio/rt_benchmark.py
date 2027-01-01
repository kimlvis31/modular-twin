"""Report propagation throughput separately from waveform generation and persistence."""
import argparse
import json
from pathlib import Path
import subprocess
import threading
import time

import numpy as np
from radio.rt_scene import Warehouse, SITES
from radio.rt_backend import PathEngine, versions


def batch(w,nt,nr):
    return PathEngine(w.static,[f'P{j+1}.T1' for j in range(nt)],
                      [f'F{j//4+1}.A{j%4+1}' for j in range(nr)],pattern='cdk-proxy')


def timed(w,engine,tick):
    start = time.perf_counter()
    engine.update(*w.frame(tick*10**9))
    ready = time.perf_counter()
    paths = engine.solve()
    end = time.perf_counter()
    return dict(tick=tick,total=end-start,update=ready-start,solve=engine.solve_s,
                extract=end-ready-engine.solve_s,links=len(paths),
                paths=sum(map(len,paths.values())),empty=sum(not z for z in paths.values()))


def monitor(done,values):
    while not done.is_set():
        try:
            raw = subprocess.check_output(['nvidia-smi','--query-gpu=memory.used',
                '--format=csv,noheader,nounits'],text=True,timeout=5)
            values.append(int(raw.splitlines()[0]))
        except (OSError,ValueError,subprocess.SubprocessError):
            return
        done.wait(.5)


def run(root,site):
    w = Warehouse(root/site)
    result = dict(site=site,hashes=w.hashes,versions=versions(),batch=[],trials=[],
                  channel=5,depth=2,rays=10000,pattern="cdk-proxy",seed=31,
                  sampling="60 one-second snapshots from t=300 through 359, all directed tag-to-anchor links")
    for nt,nr in ((1,1),(1,4),(10,16),(50,16)):
        engine = batch(w,nt,nr)
        result["batch"].append(dict(tx=nt,rx=nr,cold=timed(w,engine,328),warm=timed(w,engine,329)))
    done = threading.Event()
    memory = []
    thread = threading.Thread(target=monitor,args=(done,memory),daemon=True)
    thread.start()
    try:
        for _ in range(3):
            rows = [timed(w,engine,t) for t in range(300,360)]
            values = [r['total'] for r in rows]
            if any(r['links']!=800 for r in rows):
                raise RuntimeError("Lost link slots")
            result["trials"].append(dict(elapsed_s=sum(values),p50_s=float(np.median(values)),
                p95_s=float(np.percentile(values,95)),links_per_s=48000/sum(values),frames=rows))
            print(site,len(result["trials"]),sum(values),flush=True)
    finally:
        done.set()
        thread.join(6)
    result["gpu_used_mib_system_peak"] = max(memory,default=None)
    return result


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output",type=Path)
    args = p.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    for site in SITES:
        path = args.output/(site+".json")
        if path.exists():
            raise FileExistsError(path)
        report = run(Path(__file__).resolve().parents[2]/"outputs",site)
        with path.open("x",encoding="utf8") as out:
            json.dump(report,out,indent=2,allow_nan=False)
