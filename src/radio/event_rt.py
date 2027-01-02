"""One synchronous CUDA worker per run. Simulation time comes exclusively from the MAC."""
from contextlib import contextmanager
import json
import math
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter, perf_counter_ns
import os
from pathlib import Path
import subprocess
import sys

from common.protocol import check, digest, encode
from environments.warehouse.sources import PROJECT


def module(name):
    if name.startswith("worker"):
        return "P"+name[6:]+".T1"
    body,anchor = name.split("_a")
    return "F"+body.removeprefix("forklift")+".A"+anchor


def channel(rows):
    # Sionna cir(normalize_delays=False) already includes spreading and carrier phase.
    paths = [dict(tau_s=d, gain_re=x, gain_im=y, interactions=steps,
                  angles_rad=angles[:4], doppler_hz=angles[4])
             for d,x,y,steps,*angles in rows]
    check(all(0<=p["tau_s"]<1e-4 for p in paths),"Invalid RT delay")
    paths.sort(key=lambda p:p["tau_s"])
    direct = any(not p["interactions"] for p in paths)
    power = math.fsum(p["gain_re"]**2+p["gain_im"]**2 for p in paths)
    return dict(mode="sionna",paths=paths,los=direct,
                first_ns=paths[0]["tau_s"]*1e9 if paths else None,
                loss_db=-10*math.log10(power) if power else None)


def spectral_channel(groups,frequencies):
    """Keep each coefficient in its own carrier reference, including empty bands."""
    check(len(groups)==len(frequencies)>0,"Missing RT frequency slice")
    if len(groups)==1:
        return channel(groups[0])
    slices = [channel(rows) for rows in groups]
    paths = [dict(path,band=i) for i,part in enumerate(slices) for path in part["paths"]]
    paths.sort(key=lambda p:p["tau_s"])
    # Equal-width bands share the transmitted power. Do not count it N times.
    power = math.fsum(p["gain_re"]**2+p["gain_im"]**2 for p in paths)/len(groups)
    return dict(mode="sionna",paths=paths,frequencies_hz=frequencies,
                los=any(s["los"] for s in slices),
                first_ns=paths[0]["tau_s"]*1e9 if paths else None,
                loss_db=-10*math.log10(power) if power else None)


def ray_rows(rf):
    """Common MATLAB wire format for live packets, interferers and saved IQ."""
    count = len(rf.get("frequencies_hz",()))
    return [[p["tau_s"],p["gain_re"],p["gain_im"]]+([p["band"],count] if count else [])
            for p in rf["paths"]]


class Tracer:
    def __init__(self,process):
        self.process = process
        self.profile = Counter()

    def rpc(self,request):
        # Bound both pipe writes and reads, including the first CUDA compilation.
        future = self.io.submit(self.exchange,request)
        try:
            return future.result(timeout=300)
        except TimeoutError as exc:
            self.process.kill()
            raise RuntimeError("Sionna RT did not respond within 300s") from exc

    def exchange(self,request):
        self.process.stdin.write(encode(request)+b"\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        check(line,"Sionna RT worker stopped before replying")
        result = json.loads(line)
        if "error" in result:
            raise ValueError("Sionna RT: "+result["error"])
        return result

    def trace(self,scene_ns,senders,receivers):
        request = dict(scene_ns=scene_ns,tx=[module(x) for x in senders],
                       rx=[module(x) for x in receivers])
        if getattr(self,"live",None) is not None:
            request["motion"] = self.live.snapshot(scene_ns)
            if getattr(self,"detailed",False):
                a,b = (self.live.start_s*10**9+t for t in (self.live.times[0],self.live.times[-1]))
                delta = min(1_000_000,b-scene_ns) if scene_ns-a<1_000_000 else -1_000_000
                request["velocity_sample"] = [delta,self.live.snapshot(scene_ns+delta)]
        before = perf_counter()
        response = self.rpc(request)
        self.profile["rpc_s"] += perf_counter()-before
        return self.decode(request,response,senders,receivers)

    def trace_batch(self,jobs):
        """Reduce pipe round trips, keeping an independent solve for every TX."""
        requests = [dict(scene_ns=t,tx=[module(tx)],rx=[module(rx)]) for _,_,t,tx,rx in jobs]
        before = perf_counter()
        responses = self.rpc({"batch":requests})["batch"]
        self.profile["rpc_s"] += perf_counter()-before
        self.profile["rpc_batches"] += 1
        results = []
        for job,request,response in zip(jobs,requests,responses,strict=True):
            tx,rx = job[-2:]
            value = self.decode(request,response,[tx],[rx])[tx,rx]
            results.append((value,self.last_interval,self.solve_intervals))
        return results

    def decode(self,request,response,senders,receivers):
        self.solve_intervals = response["solve_ns"]
        check(len(self.solve_intervals)==len(response["frequencies_hz"]),"Incomplete RT solve")
        self.last_interval = response.get("work_ns")
        self.profile["queries"] += 1
        self.profile.update(response.get("timing",{}))
        check(response["request"]==request,"Mismatched radio event or clock")
        poses = response["positions"]
        results = {(tx,rx):(poses[module(tx)],poses[module(rx)],spectral_channel(rows,response["frequencies_hz"]))
                for (tx,rx),rows in zip(((a,b) for a in senders for b in receivers),
                                       response["paths"],strict=True)}
        if "mounts" in response:
            for (tx,rx),(_,_,rf) in results.items():
                rf["mounts"] = [response["mounts"][module(key)] for key in (tx,rx)]
        return results


@contextmanager
def open_tracer(cfg,scene):
    python = PROJECT/".venv-rt"/("Scripts/python.exe" if os.name=="nt" else "bin/python")
    check(python.is_file(),"Base schedules require .venv-rt. See docs/rt-capture.md")
    with subprocess.Popen([str(python),"-B","-s","-P","-u","-m","radio.event_rt"],
            env=dict(os.environ,PYTHONPATH=str(PROJECT/"src")),stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as proc:
        try:
            tracer = Tracer(proc)
            tracer.io = ThreadPoolExecutor(1,thread_name_prefix="rt-pipe")
            tracer.detailed = bool(cfg.get("fidelity"))
            tracer.runtime = tracer.rpc(dict(site=cfg["schedule_id"],schedule=scene["schedule_hash"],
                                              fidelity=cfg.get("fidelity"),
                                              source_json=json.dumps(scene["schedule"],separators=(",",":")),
                                              channel=cfg["device"]["channel"],settings=cfg["rt_events"]))
            check(tracer.runtime["inputs"]["assets"]==scene["usd_assets"],"Controller and RT assets differ")
            yield tracer
        finally:
            tracer.io.shutdown()
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)


def serve():
    from radio.rt_scene import Warehouse,SITES
    from radio.rt_backend import PathEngine,versions
    request = json.loads(sys.stdin.buffer.readline())
    check(request["site"] in SITES,"Invalid RT site")
    detail = request.get("fidelity")
    world = Warehouse(PROJECT/"outputs"/request["site"],json.loads(request.pop("source_json")),bool(detail))
    if detail:
        from radio.clearance import Survey
        survey = Survey(world,detail)
        world.hashes["physical"] = survey.audit
        request["settings"]["materials"] = survey.materials
    check(digest(world.source)==request["schedule"],"Controller and RT schedules differ")
    print(json.dumps(dict(**versions(),inputs=world.hashes)),flush=True)
    settings = request["settings"]
    plan = settings.pop("frequency_plan")
    frequencies = plan["frequencies_hz"]
    solver = None
    def trace(event):
        nonlocal solver
        work_start = perf_counter_ns()
        tic = perf_counter()
        moving,radios = world.frame(event["scene_ns"],event.get("motion"))
        # Device slots are reusable, propagation results are never reused across timestamps.
        tx,rx = event["tx"],event["rx"]
        if solver is None or len(tx)!=len(solver.tx) or len(rx)!=len(solver.rx):
            solver = PathEngine(world.static,[f"T{i}" for i in range(len(tx))],
                                [f"R{i}" for i in range(len(rx))],
                                channel=request["channel"],**request["settings"])
        positions = {k:radios[k][0] for k in tx+rx}
        solver.update(moving,dict(zip(solver.tx+solver.rx,[radios[k] for k in tx+rx],strict=True)))
        if detail:
            velocities = survey.velocities(event,positions)
            for slot,key in zip(solver.tx+solver.rx,tx+rx,strict=True):
                solver.devices[slot].velocity = velocities[key]
        ready = perf_counter()
        # Advance the scene once, even for an even number of sub-bands.
        groups = [[] for _ in range(len(tx)*len(rx))]
        intervals = []
        solve_s = 0.
        for frequency in frequencies:
            paths = solver.solve(frequency)
            solve_s += solver.solve_s
            intervals.append(solver.solve_interval)
            for group,pair in zip(groups,((a,b) for a in solver.tx for b in solver.rx),strict=True):
                group.append(paths[pair])
        timing = dict(scene_s=ready-tic,solve_cir_s=solve_s,frequency_solves=len(frequencies),
                      extract_s=perf_counter()-ready-solve_s)
        response = dict(request=event,positions=positions,timing=timing,
                        work_ns=(work_start,perf_counter_ns()),solve_ns=intervals,
                        frequencies_hz=frequencies,paths=groups)
        if detail:
            response["mounts"] = {k:dict(yaw_rad=radios[k][1],velocity_m_s=velocities[k]) for k in positions}
        return response

    for line in sys.stdin.buffer:
        event = json.loads(line)
        if "contact" in event:
            response = survey.evaluate(event["contact"],event["frames"])
        else:
            response = {"batch":[trace(e) for e in event["batch"]]} if "batch" in event else trace(event)
        sys.stdout.buffer.write(encode(response)+b"\n")
        sys.stdout.buffer.flush()


if __name__=="__main__":
    try:
        serve()
    except Exception as exc:
        print(json.dumps(dict(error=str(exc))),flush=True)
        sys.exit(1)
