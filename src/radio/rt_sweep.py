"""Sensitivity checks, separate from production waveforms and policies."""
from pathlib import Path
import argparse
import json
import time

from radio.rt_scene import Warehouse
from radio.rt_backend import CARRIERS, BANDWIDTH, PathEngine, mi, np, versions
from environments.warehouse.sources import PROJECT


def response(solver,frequency,offsets,**settings):
    solver.scene.frequency = frequency
    paths = solver.solver(solver.scene, **(solver.settings | settings))
    return paths.cfr(mi.Float(offsets),normalize=False,normalize_delays=False,
                     out_type="numpy").reshape(len(solver.rx),-1)


def relative(a,b):
    return float(np.linalg.norm(a-b)/max(np.linalg.norm(b),1e-30))


def study():
    w = Warehouse(PROJECT/"outputs"/"a3_base")
    center = 328000000000
    report = dict(scene=w.hashes,versions=versions(),seed=31,t_ns=center,tx="P2.T1",
                  rx="F2.A1 through F2.A4",band={},depth=[],interval=[],effects={})
    offsets = np.linspace(-BANDWIDTH/2,BANDWIDTH/2,65)
    for channel,fc in CARRIERS.items():
        solver = PathEngine(w.static,["P2.T1"],[f"F2.A{i}" for i in range(1,5)],
                            channel=channel,pattern="cdk-proxy")
        solver.update(*w.frame(center))
        approx = response(solver,fc,offsets)
        actual = np.hstack([response(solver,fc+float(x),[0.]) for x in offsets])
        report["band"][channel] = [
            dict(points=1+64//stride,relative_l2=relative(approx[:,::stride],actual[:,::stride]),
                 links=[relative(a[::stride],b[::stride]) for a,b in zip(approx,actual)])
            for stride in (16,4,1)]
        print(channel,report["band"][channel],flush=True)
    solver = PathEngine(w.static,["P2.T1"],[f"F2.A{i}" for i in range(1,5)],pattern="cdk-proxy")
    solver.update(*w.frame(center))
    for depth in (1,2,3):
        refs = []
        for rays in (10000,100000,1000000):
            start = time.perf_counter()
            paths = solver.solve(max_depth=depth,samples_per_src=rays,max_num_paths_per_src=rays)
            refs.append((rays, time.perf_counter()-start,sum(map(len,paths.values())),
                         response(solver,CARRIERS[5],offsets,max_depth=depth,
                                  samples_per_src=rays,max_num_paths_per_src=rays)))
        for rays,elapsed,count,values in refs:
            report["depth"].append(dict(depth=depth,rays=rays,elapsed_s=elapsed,paths=count,
                                         relative_l2_to_1M=relative(values,refs[-1][3])))
    for name in ("transmission","diffuse","diffraction"):
        alt = PathEngine(w.static,solver.tx,solver.rx,pattern="cdk-proxy",**{name:True})
        alt.update(*w.frame(center))
        groups = alt.solve()
        report["effects"][name]=dict(paths=sum(map(len,groups.values())),
              matching=sum(any(step[0]==name for step in r[3]) for group in groups.values() for r in group))
    for t in (326500000000,328000000000,328500000000,330500000000,333500000000):
        solver.update(*w.frame(t))
        held = response(solver,CARRIERS[5],offsets)
        for ms in (1,5,10,50):
            solver.update(*w.frame(t+ms*1000000))
            live = response(solver,CARRIERS[5],offsets)
            report["interval"].append(dict(t_ns=t,ms=ms,relative_l2=relative(held,live)))
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    target=parser.parse_args().output
    if target.exists():
        raise FileExistsError(target)
    results=study()
    with target.open("x",encoding="utf8") as out:
        json.dump(results,out,indent=2,allow_nan=False)
