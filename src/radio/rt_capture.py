"""Offline reference channel and waveform capture. Run with the isolated RT interpreter."""
import argparse
from contextlib import closing, nullcontext
import json
from pathlib import Path
import time

from environments.warehouse.sources import PROJECT, fingerprint
from radio.rt_backend import PathEngine, versions, CARRIERS, BANDWIDTH
from radio.rt_scene import SITES, Warehouse, MATERIALS
from radio.rt_options import add_arguments, selected, validate
from radio.rt_store import connect, store, verify
from radio.rt_wave import MatlabIQ


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site",choices=SITES,default="a3_base")
    parser.add_argument("--output",required=True,type=Path)
    parser.add_argument("--start-ms",type=int,default=325000)
    parser.add_argument("--duration-ms",type=int,default=10000)
    parser.add_argument("--step-ms",type=int,default=100)
    parser.add_argument("--channel",type=int,choices=CARRIERS,default=5)
    parser.add_argument("--tx",nargs="+",default=["P2.T1"])
    parser.add_argument("--rx",nargs="+",default=[f"F2.A{i}" for i in range(1,5)])
    parser.add_argument("--all-links",action="store_true")
    parser.add_argument("--paths-only",action="store_true")
    parser.add_argument("--pattern",choices=["iso","cdk-proxy","dipole"],default="cdk-proxy")
    add_arguments(parser,prefix="")
    parser.add_argument("--resume",action="store_true")
    a = parser.parse_args(argv)
    validate(parser,a,prefix="")
    for key,value in selected(a,prefix="").items():
        setattr(a,key,value)
    if min(a.step_ms,a.duration_ms,a.rays)<=0 or a.start_ms<0 or a.start_ms+a.duration_ms>3600000:
        parser.error("Select a positive recording interval inside the first hour")
    if a.all_links:
        a.tx = [f"P{i}.T1" for i in range(1,51)]
        a.rx = [f"F{i}.A{j}" for i in range(1,5) for j in range(1,5)]
    if len(set(a.tx+a.rx))!=len(a.tx+a.rx):
        parser.error("Each module must appear once")
    return a


def capture(a):
    start = time.perf_counter()
    world = Warehouse(PROJECT/"outputs"/a.site)
    settings = dict(channel=a.channel,pattern=a.pattern,**selected(a,prefix=""))
    solver = PathEngine(world.static,a.tx,a.rx,**settings)
    times = range(a.start_ms*1000000,(a.start_ms+a.duration_ms)*1000000,a.step_ms*1000000)
    if not set(a.tx+a.rx) <= world.frame(times[0])[1].keys():
        raise ValueError("Unknown tag or anchor")
    directory = Path(__file__).resolve().parent
    sources = [directory/name for name in ("rt_backend.py","rt_wave.py","rt_scene.py",
               "rt_store.py","rt_capture.py","rt_options.py","matlab/mt_rt_iq.m")]
    sources.append(directory.parent/"environments/warehouse/usd_assets.py")
    manifest = dict(format="mt.rt.v1",versions=versions(),site=a.site,tx=a.tx,rx=a.rx,
        paths_only=a.paths_only,settings=settings,bandwidth_hz=BANDWIDTH,
        channel_model="center-frequency coefficients, absolute path delays",
        clock="independent frozen scenes, no within-frame Doppler",
        start_ns=times.start,stop_ns=times.stop,step_ns=times.step,
        schedule=world.hashes,source={p.name:fingerprint(p) for p in sources},
        mounts=world.source['anchors_m'],tag_offset_from_floor_m=list(world.tag),
        materials=MATERIALS,body_proxy=dict(epsilon_r=35,conductivity_S_m=4),
        iq="zlib complex64 little endian, unit mean TX power, noise-free, antenna input equivalent",
        tx_profile="BPRF code 9 PLEN 64 STS off PSDU 32",
        tx_reference="waveform snapshot 0, same reference signal on independent links")
    engine = nullcontext() if a.paths_only else MatlabIQ(a.channel,a.seed)
    with engine as iq:
        if iq:
            manifest['matlab'] = iq.version
        db,offset = connect(a.output,manifest,times,len(a.tx)*len(a.rx),a.resume)
        with closing(db):
            print(f"Ready in {time.perf_counter()-start:.2f}s, resuming at frame {offset}",flush=True)
            for index,t in enumerate(times[offset:],offset+1):
                before = time.perf_counter()
                moving,positions = world.frame(t)
                solver.update(moving,positions)
                ready = time.perf_counter()
                pairs = solver.solve()
                traced = time.perf_counter()
                rows = list(pairs.values())
                # Limit peak MATLAB engine transfer size to eight waveforms.
                outputs = (iq.render(rows[i:i+8]) for i in range(0,len(rows),8)) if iq else []
                timings = (ready-before,solver.solve_s,traced-ready-solver.solve_s,
                           time.perf_counter()-traced)
                store(db,t,positions,pairs,CARRIERS[a.channel],outputs,timings)
                if index%10==0 or index==len(times):
                    print(f"{a.site} {index}/{len(times)} at {t} ns",flush=True)
            with db:
                db.execute("UPDATE rt_run SET complete=1")
    return verify(a.output)


if __name__ == "__main__":
    print(json.dumps(capture(arguments()),indent=2))
