"""Paired experiments. Each condition consumes exactly the same physical samples."""

from contextlib import ExitStack
import csv
import hashlib
import json
import math
from pathlib import Path
import time
import uuid

from physics import Physics, connection
from physics_worker import FRAME
from ranging import ranging
from twin_wire import boundary, check, digest, encode, unique
from warehouse.routes import Timeline, plan
from warehouse.sources import audit, DEFAULT_DATA, fingerprint, PROJECT
from warehouse.medium import Network, resolve

DEFAULT = PROJECT / "scenarios/warehouse/a03.json"


def settings(path):
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    encode(cfg)
    check(cfg.keys() == json.loads(DEFAULT.read_text(encoding="utf8")).keys()
          and cfg["format"] == "mt.warehouse.v1", "Settings format")
    for key,lo,hi in (("start_s",0,86400),("seconds",1,86400),("slots",1,8),
                      ("fleet",1,8),("people",1,8),("retries",0,7),("delay_ms",0,60000)):
        check(type(cfg[key]) is int and lo <= cfg[key] <= hi, key)
    check(cfg["assets"] in ("procedural","library"),"Asset source")
    check(cfg["rate_hz"] in (5,10,15,20,30,60) and type(cfg["rate_hz"]) is int,"Decision frequency")
    for key in ("seeds","policies"):
        check(isinstance(cfg[key],list) and cfg[key] and len(set(cfg[key]))==len(cfg[key]),key)
    check(all(type(s) is int and 0<=s<2**32 for s in cfg["seeds"]), "Seeds")
    check(set(cfg["policies"]) <= {"fixed","adaptive"}, "Policy")
    check(0 <= cfg["loss"] <= 1 and 0 <= cfg["occluded_loss"] <= 1 and cfg["threshold_m"]>0, "Radio")
    for box in cfg["screens"]:
        check(len(box)==6 and all(math.isfinite(x) for x in box)
              and all(a<b for a,b in zip(box[:3],box[3:])), "Screen bounds")
    e = cfg["energy"]
    check(e.keys()=={"volts","tx_ma","rx_ma","idle_ma","frame_us"} and e["volts"]>0 and
          0<=e["idle_ma"]<=min(e["tx_ma"],e["rx_ma"]) and 0<e["frame_us"]<=250, "Energy")
    resolve(cfg["modules"])
    return cfg


def validate_links(path):
    """One row per attempted link. Calibration runs never enter the holdout statistics."""
    seen, splits, errors, residuals = set(), {}, [], []
    total = observed = simulated = 0
    with path.open(encoding="utf-8-sig",newline="") as f:
        for row in csv.DictReader(f):
            run, key, split = row["run"], row["attempt"], row["split"]
            check(run and key and (run,key) not in seen, "Duplicate or empty attempt")
            seen.add((run,key))
            check(split in ("calibration","holdout") and splits.setdefault(run,split)==split, "Run leakage")
            if split != "holdout":
                continue
            truth = float(row["truth_m"])
            check(math.isfinite(truth) and truth>=0, "Ground truth")
            actual, model = [float(row[k]) if row[k].strip() else None for k in ("observed_m","simulated_m")]
            check(all(v is None or (math.isfinite(v) and v>=0) for v in (actual,model)), "Distance")
            total += 1
            observed += actual is not None
            simulated += model is not None
            if actual is not None:
                errors.append(actual-truth)
            if actual is not None and model is not None:
                residuals.append(model-actual)
    check(total>0,"No holdout attempts")

    def metrics(values):
        n = len(values)
        return dict(n=n,mae_m=sum(map(abs,values))/n if n else None,
                    rmse_m=math.sqrt(sum(x*x for x in values)/n) if n else None)
    return dict(attempts=total,observed_rate=observed/total, simulated_rate=simulated/total,
                observed_vs_truth=metrics(errors), simulated_vs_observed=metrics(residuals),
                file_sha256=fingerprint(path), status="descriptive_only")


def experiment(cfg, args, output=None):
    specs = resolve(cfg["modules"])
    scene = plan(DEFAULT_DATA,cfg["fleet"],cfg["jobs"],cfg["people"],cfg["assets"])
    timeline = Timeline(scene)
    p = {k:cfg[k] for k in ("fleet","people","jobs","start_s","assets")}
    p.update(scene_id="a03",view=args.view)
    n = 60//cfg["rate_hz"]
    steps = cfg["seconds"]*cfg["rate_hz"]
    clock = dict(physics_hz=60,ticks_per_window=n,windows=steps)
    params = dict(clock=clock,profile=p,frame=FRAME,seed=cfg["seeds"][0])
    check(args.physics=="isaac" or not args.view,"--view requires Isaac Sim")
    check(args.radio=="matlab" or args.channel=="ideal","Select MATLAB for channel simulation")
    remote = (args.remote,args.port) if args.remote else None
    run_id = "w"+uuid.uuid4().hex
    code = {f.relative_to(PROJECT).as_posix():fingerprint(f) for part in ("src","modules")
            for f in sorted((PROJECT/part).rglob("*")) if f.suffix in (".py",".m",".json",".html")}
    meta = dict(config=cfg, scene_hash=digest(scene), source=scene["input_sha256"],
                modules={k:v.metadata for k,v in specs.items()}, clock=clock, code=code,
                physics=args.physics,radio=args.radio,channel=args.channel,receiver=args.receiver)
    mid = "m"+digest(meta)
    visual = args.dashboard or args.desktop or args.record
    frames = []
    stride = max(1,math.ceil(steps/2400))
    if args.camera:
        p["capture"] = dict(stride=stride, last=steps-1)
    path_hash = hashlib.sha256()
    trace_hash = hashlib.sha256()
    def write(value):
        if output is not None:
            output.write(encode(value)+b"\n")

    write(dict(kind="open",run_id=run_id,manifest_id=mid,manifest=meta,events=scene["events"]))
    started = time.perf_counter()
    with ExitStack() as stack:
        measure = stack.enter_context(ranging(args.radio,args.channel,args.receiver))
        networks = {f"{seed}/{mode}":Network(cfg,specs,mode,seed,scene,stack,measure,args.channel)
                    for seed in cfg["seeds"] for mode in cfg["policies"]}
        sock = stack.enter_context(connection(args.physics,remote))
        world = Physics(sock,run_id,"sim",params,args.physics,mid,scene)
        stack.callback(world.close)
        ready = time.perf_counter()
        for k in range(steps):
            a,b = boundary(k*n,60),boundary((k+1)*n,60)
            ctx = dict(run_id=run_id,step_id=k,t0_ns=a,t1_ns=b)
            world.on_boundary(ctx)
            rows = world.step({})["poses"]
            t = cfg["start_s"]+k*n/60
            cargo = timeline.cargo(t)
            decisions = {label:net.step(ctx,rows,cargo) for label,net in networks.items()}
            world.commit()
            path_hash.update(encode(rows))
            trace_hash.update(encode(decisions))
            write(dict(kind="step",**ctx,scene_s=t,cargo=cargo,poses=rows,results=decisions))
            if visual and (k%stride==0 or k==steps-1):
                frames.append(dict(k=k,t=t,poses=[r for r in rows if r["tick"]==k*n],
                                   cargo=cargo,results=decisions))
                if args.camera:
                    frames[-1]["jpeg"] = world.jpeg
        elapsed = time.perf_counter()-ready
        summary = dict(run_id=run_id,manifest_id=mid,path_sha256=path_hash.hexdigest(),
                       decisions_sha256=trace_hash.hexdigest(),steps=steps,actors=len(scene["tracks"]),
                       tasks=len(scene["events"]),completed=sum(e["dropped_s"]<=cfg["start_s"]+cfg["seconds"]
                                                                for e in scene["events"]),
                       planned_end_s=scene["duration_s"],worker_retries=world.rpc.retries,
                       startup_s=ready-started,execution_s=elapsed,windows_per_s=steps/elapsed,
                       runs={label:net.summary() for label,net in networks.items()})
    write(dict(kind="close",**summary))
    if visual:
        from warehouse.studio import export, options, save_record
        data = dict(scene=scene,frames=frames,summary=summary,config=cfg,options=options(),
                    mode=args.physics+" / "+args.radio+" / "+args.channel)
        if args.record:
            save_record(args.record,data)
        if args.dashboard:
            export(args.dashboard,data)
        if args.desktop:
            from warehouse.desktop import show
            show(data)
    return summary


def launch(args):
    if args.audit_data:
        return audit(DEFAULT_DATA)
    if args.validate_links:
        return validate_links(args.validate_links)
    cfg = settings(args.warehouse)
    if args.plan_only:
        scene = plan(DEFAULT_DATA,cfg["fleet"],cfg["jobs"],cfg["people"],cfg["assets"])
        return dict(hash=digest(scene),events=scene["events"],planned_end_s=scene["duration_s"])
    if args.record:
        check(not args.record.exists() and args.record.suffix.lower()==".mtr"
              and args.record!=args.trace, "Use a new .mtr file")
    if args.dashboard:
        check(not args.dashboard.exists() and args.dashboard.suffix.lower()==".html"
              and args.dashboard!=args.trace,"Use a new HTML file")
    with ExitStack() as stack:
        out = stack.enter_context(args.trace.open("xb")) if args.trace else None
        return experiment(cfg,args,out)
