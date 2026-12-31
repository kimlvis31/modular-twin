"""Paired experiments. Each condition consumes exactly the same physical samples."""

from contextlib import ExitStack
import csv
import platform
from importlib.metadata import PackageNotFoundError, version
import json
import math
from pathlib import Path
import sys
import time
import uuid

from controller.session import Physics
from controller.connection import connection
from common.contracts import FRAME
from common.version import VERSIONS, worker_signature
from environments.warehouse.geometry import attach, Window, scene_index
from radio.ranging import ranging
from common.protocol import boundary, check, digest, encode, unique
from environments.warehouse.routes import plan
from environments.warehouse.sources import audit, DEFAULT_DATA, fingerprint, PROJECT
from network.medium import Network
from network.pipeline import resolve
from network.pipeline import timing
from environments.warehouse.motion import configure, audit_motion
from storage.journal import Journal, TraceHash, at, frame_of
from storage.readings import ServerInputs

DEFAULT = PROJECT / "scenarios/warehouse/a03.json"


def settings(path):
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    encode(cfg)
    required = json.loads(DEFAULT.read_text(encoding="utf8")).keys()
    optional = {"timing","graph","motion","propagation","radio_profile","mac","attempt_budget","device","run_attempt_budget"}
    check(required <= cfg.keys() <= required | optional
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
    check(all(type(cfg[k]) in (float,int) for k in ("loss","occluded_loss","threshold_m")), "Radio numbers")
    check(0 <= cfg["loss"] <= 1 and 0 <= cfg["occluded_loss"] <= 1 and cfg["threshold_m"]>0, "Radio")
    for box in cfg["screens"]:
        check(len(box)==6 and all(type(x) in (float,int) and math.isfinite(x) for x in box)
              and all(a<b for a,b in zip(box[:3],box[3:])), "Screen bounds")
    e = cfg["energy"]
    check(e.keys()=={"volts","tx_ma","rx_ma","idle_ma","frame_us"} and
          all(type(v) in (float,int) for v in e.values()) and e["volts"]>0 and
          0<=e["idle_ma"]<=min(e["tx_ma"],e["rx_ma"]) and 0<e["frame_us"]<=250, "Energy")
    resolve(cfg["modules"],cfg.get("graph"))
    from radio import propagation
    from network import mac
    from radio.device import configure as configure_device
    configure_device(cfg)
    check(type(cfg.get("run_attempt_budget",1)) is int and cfg.get("run_attempt_budget",1)>0,
          "Run attempt limit")
    propagation.validate(cfg)
    mac.validate(cfg)
    check("radio_profile" not in cfg or "propagation" in cfg,"Missing channel profile")
    budget = cfg.get("attempt_budget",1)
    check(type(budget) is int and 1<=budget<=cfg["slots"]*min(cfg["fleet"],cfg["people"]),"Attempt budget")
    check(type(e["frame_us"]) is int,"Frame duration in integer microseconds")
    if "radio_profile" in cfg:
        r = cfg["radio_profile"]
        check("mac" in cfg,"Packet receiver requires MAC")
        check(r.get("snr_source","mac") in ("profile","mac") and 0<r.get("sync_min",.08)<=1,
              "Receiver SNR source or sync level")
        extra = {"equalizer","taps"} if "device" in cfg else set()
        check(r.keys() <= extra | {"clock_ppm","antenna_ns","jitter_ns","snr_db","threshold","snr_source","sync_min"},
              "Unknown receiver setting")
        check(cfg["mac"]["wake_us"]+cfg["mac"]["process_us"]+(653 if cfg.get("device") else 644)<=1000,"HPRF exchange exceeds slot")
    timing(cfg)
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


def check_cancelled(args):
    if getattr(args, "cancelled", None) and args.cancelled():
        raise RuntimeError("Simulation cancelled")


def experiment(cfg, args, output=None):
    check_cancelled(args)
    check("radio_profile" not in cfg or args.radio=="matlab","radio_profile requires --radio matlab")
    check(not cfg.get("radio_profile") or args.channel!="ideal",
          "Choose --channel auto, los or nlos for a waveform profile")
    check(not cfg.get("propagation") or cfg.get("radio_profile") or cfg.get("mac"),
          "Propagation needs a radio profile or SINR MAC")
    check(args.radio=="matlab" or args.receiver=="peak","Receiver mode requires MATLAB")
    check(not cfg.get("radio_profile") or cfg.get("mac"),"Packet receiver requires MAC")
    check(not (args.radio=="matlab" and args.channel!="ideal" and cfg.get("mac") and
               not cfg.get("radio_profile")),"Waveform MAC requires a receiver profile")
    specs = resolve(cfg["modules"],cfg.get("graph"))
    scene = plan(DEFAULT_DATA,cfg["fleet"],cfg["jobs"],cfg["people"],cfg["assets"],
                     parking_mode=(cfg.get("motion") or {}).get("parking","original"))
    configure(scene,cfg.get("motion"))
    attach(scene,cfg)
    index = scene_index(scene)
    timeline = index[0]
    p = {k:cfg[k] for k in ("fleet","people","jobs","start_s","assets")}
    p.update(scene_id="a03",radio_scene=scene["radio_scene"],view=args.view,motion=cfg.get("motion"))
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

    visual = args.dashboard or args.desktop or args.record
    frames = []
    stride = max(1,math.ceil(steps/2400))
    # Only sampled visual exports need an extra snapshot. A receipt may refer
    # to a packet from a skipped window. Leave the journal and trace untouched.
    readings = ServerInputs() if visual and stride > 1 else None

    def retain(frame):
        k = frame["k"]
        if readings:
            inputs = readings.consume(frame["results"], boundary(k, cfg["rate_hz"]))
        if k % stride == 0 or k == steps-1:
            if readings:
                frame["server_inputs"] = inputs
            frames.append(frame)

    mode_name = args.physics+" / "+args.radio+" / "+args.channel
    path_hash = TraceHash()
    trace_hash = TraceHash()
    def write(value):
        if output is not None:
            output.write(encode(value)+b"\n")

    started = time.perf_counter()
    with ExitStack() as stack:
        from viewer.studio import options
        check_cancelled(args)
        measure = stack.enter_context(ranging(args.radio,args.channel,args.receiver))
        packages = {}
        for name in ("PySide6-Essentials","pyarrow","imageio-ffmpeg"):
            try:
                packages[name] = version(name)
            except PackageNotFoundError:
                packages[name] = None
        meta["runtime"] = dict(python=platform.python_version(),platform=platform.platform(),
                               packages=packages,worker=worker_signature(),engine_version=VERSIONS[args.physics],
                               hash_format="sha256-chain-v1",**getattr(measure,"runtime",{}))
        mid = "m"+digest(meta)
        start = 0
        journal = None
        if args.journal:
            header = dict(run_id=run_id,manifest_id=mid,manifest=meta,scene=scene,options=options(cfg["modules"]),mode=mode_name)
            journal = Journal(args.journal,args.resume,header)
            stack.callback(journal.close)
            start = journal.start
            run_id = journal.header["run_id"]
            p["resume_step"] = start
        write(dict(kind="open",run_id=run_id,manifest_id=mid,manifest=meta,events=scene["events"]))
        networks = {f"{seed}/{mode}":Network(cfg,specs,mode,seed,scene,stack,measure,args.channel)
                    for seed in cfg["seeds"] for mode in cfg["policies"]}
        if journal:
            journal.recover(networks,path_hash,trace_hash)
        check_cancelled(args)
        sock = stack.enter_context(connection(args.physics,remote))
        world = Physics(sock,run_id,"sim",params,args.physics,mid,scene)
        stack.push(world.finish_session)
        ready = time.perf_counter()
        ping_max = ping_total = world.heartbeat(start)
        ping_count = 1
        cost = dict(physics=0.,radio_and_policy=0.,commit=0.,storage=0.)
        for k in range(start,steps):
            check_cancelled(args)
            if k>start and (k-start)%cfg["rate_hz"]==0:
                ping = world.heartbeat(k)
                ping_count += 1
                ping_total += ping
                ping_max = max(ping_max,ping)
            a,b = boundary(k*n,60),boundary((k+1)*n,60)
            ctx = dict(run_id=run_id,step_id=k,t0_ns=a,t1_ns=b)
            tic = time.perf_counter()
            world.on_boundary(ctx)
            rows = world.step({})["poses"]
            arrived = time.perf_counter()
            cost["physics"] += arrived-tic
            t = cfg["start_s"]+k*n/60
            cargo = timeline.cargo(t)
            window = Window(scene,rows,cfg["start_s"],index)
            decisions = {label:net.step(ctx,window) for label,net in networks.items()}
            decided = time.perf_counter()
            cost["radio_and_policy"] += decided-arrived
            world.commit()
            ack = time.perf_counter()
            cost["commit"] += ack-decided
            path_hash.update(encode(rows))
            trace_hash.update(encode(decisions))
            row = dict(kind="step",**ctx,scene_s=t,cargo=cargo,poses=rows,results=decisions)
            if cfg.get("motion"):
                row["motion"] = audit_motion(rows,cargo,cfg["motion"],60,scene["grid"],
                                              lambda tick: timeline.cargo(cfg["start_s"]+tick/60))
            if journal:
                journal.commit(row,networks,path_hash,trace_hash)
            elif visual:
                retain(frame_of(row))
            write(row)
            cost["storage"] += time.perf_counter()-ack
        elapsed = time.perf_counter()-ready
        summary = dict(timing=timing(cfg),runtime=meta["runtime"],run_id=run_id,manifest_id=mid,path_sha256=path_hash.hexdigest(),
                       decisions_sha256=trace_hash.hexdigest(),steps=steps,actors=len(scene["tracks"]),
                       tasks=len(scene["events"]),completed=sum(e["dropped_s"]<=cfg["start_s"]+cfg["seconds"]
                                                                for e in scene["events"]),
                       crossings=scene.get("crossings",{}),
                       planned_end_s=scene["duration_s"],worker_retries=world.rpc.retries,
                       startup_s=ready-started,execution_s=elapsed,windows_per_s=(steps-start)/max(elapsed,1e-9),
                       resumed_at=start,heartbeat_count=ping_count,max_ping_ms=ping_max,
                       runs={label:net.summary() for label,net in networks.items()})
        summary["performance"] = dict(session_windows=steps-start,seconds=cost,
            simulation_speed=(steps-start)/cfg["rate_hz"]/max(elapsed,1e-9),
            packet_calls=dict(measure.calls) if hasattr(measure,"calls") else None,
            packet_cache=measure.cache_info()._asdict() if hasattr(measure,"cache_info") else None,
            transport="tls" if remote else "local",ping_mean_ms=ping_total/ping_count)
        if journal:
            journal.finish(summary)
            if visual:
                for k in range(steps):
                    retain(at(journal.db,k))
    write(dict(kind="close",**summary))
    if output is not None:
        output.flush()
    if visual:
        from viewer.studio import export, save_record
        data = dict(scene=scene,frames=frames,summary=summary,config=cfg,options=options(cfg["modules"]),
                    mode=mode_name)
        if args.camera:
            from viewer.render import capture
            try:
                render_s = capture(data,remote)
            except Exception as error:
                for frame in frames:
                    frame.pop("jpeg",None)
                summary["camera_error"] = str(error)
            else:
                print(f"Rendered {len(frames)} frames in {render_s:.2f} s",file=sys.stderr)
        if args.record:
            check_cancelled(args)
            save_record(args.record,data)
        if args.dashboard:
            export(args.dashboard,data)
        if args.desktop:
            from viewer.desktop import show
            show(data)
    return summary


def launch(args):
    if args.audit_data:
        return audit(DEFAULT_DATA)
    if args.validate_links:
        return validate_links(args.validate_links)
    cfg = settings(args.warehouse)
    seen = set()
    for assignment in getattr(args, "assign", []):
        role, _, name = assignment.partition("=")
        check(role in cfg["modules"] and name and role not in seen, "Invalid module assignment")
        cfg["modules"][role] = name
        seen.add(role)
    if seen:
        resolve(cfg["modules"], cfg.get("graph"))
    mode = getattr(args, "sensing", None)
    if mode:
        cfg["policies"] = ["fixed", "adaptive"] if mode == "both" else [mode]
    if getattr(args,"dwm_channel",None):
        from radio.device import configure as configure_device
        check("device" in cfg,"--dwm-channel requires a DWM3001CDK scenario")
        cfg["device"]["channel"] = args.dwm_channel
        configure_device(cfg)
    if args.plan_only:
        scene = plan(DEFAULT_DATA,cfg["fleet"],cfg["jobs"],cfg["people"],cfg["assets"],
                     parking_mode=(cfg.get("motion") or {}).get("parking","original"))
        configure(scene,cfg.get("motion"))
        attach(scene,cfg)
        return dict(hash=digest(scene),events=scene["events"],planned_end_s=scene["duration_s"],
                    crossings=scene.get("crossings",{}))
    if args.record:
        check(not args.record.exists() and args.record.suffix.lower()==".mtr"
              and args.record!=args.trace, "Use a new .mtr file")
    if args.dashboard:
        check(not args.dashboard.exists() and args.dashboard.suffix.lower()==".html"
              and args.dashboard!=args.trace,"Use a new HTML file")
    if args.journal:
        check(args.journal!=args.trace and args.journal.suffix.lower() in (".db",".sqlite"),"Use a .sqlite or .db journal")
        check(args.journal.is_file() if args.resume else not args.journal.exists(),"Check journal path and --resume")
    with ExitStack() as stack:
        out = stack.enter_context(args.trace.open("xb")) if args.trace else None
        for attempt in range(args.reconnect+1):
            try:
                return experiment(cfg,args,out)
            except (ConnectionError,TimeoutError):
                if attempt>=args.reconnect or not args.journal.is_file():
                    raise
                args.resume = True
                time.sleep(min(5.,.25*2**min(attempt,5)))
