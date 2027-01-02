"""Paired experiments. Each condition consumes exactly the same physical samples."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import copy, deepcopy
import csv
import platform
import ssl
from importlib.metadata import PackageNotFoundError, version
import json
import math
from pathlib import Path
import sys
import time
import uuid

from controller.session import Physics
from controller.monitor import Monitor
from core.domains import engine,program,prepare,catalog,validate_site
from controller import batch
from controller.connection import connection
from common.contracts import FRAME
from common.version import VERSIONS, worker_signature
from environments.warehouse.geometry import attach, Window, scene_index
from radio.ranging import ranging
from common.protocol import boundary, check, digest, encode, unique
from environments.warehouse.routes import plan
from environments.warehouse.sources import audit, DEFAULT_DATA, fingerprint, PROJECT
from network.pipeline import resolve
from network.pipeline import timing
from environments.warehouse.motion import configure, audit_motion
from storage.journal import Journal, TraceHash, at, frame_of
from storage.readings import ServerInputs

DEFAULT = PROJECT / "scenarios/warehouse/a03.json"


def settings(path,*,legacy_modules=True):
    cfg = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    encode(cfg)
    required = json.loads(DEFAULT.read_text(encoding="utf8")).keys()
    optional = {"storage","timing","graph","motion","propagation","radio_profile","mac","attempt_budget","device","run_attempt_budget","firmware","hardware","firmware_options","serial_port"}
    check(required <= cfg.keys() <= required | optional
          and cfg["format"] == "mt.warehouse.v1", "Settings format")
    for key,lo,hi in (("start_s",0,86400),("seconds",1,86400),("slots",1,8),
                      ("fleet",1,8),("people",1,8),("retries",0,7),("delay_ms",0,60000)):
        check(type(cfg[key]) is int and lo <= cfg[key] <= hi, key)
    if cfg["jobs"] == "a03_people":
        check(cfg.get("storage") in ("COL","CTD") and cfg["fleet"] == 4 and cfg["people"] == 8
              and cfg["assets"] == "library" and not cfg.get("motion"), "A03 People settings")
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
    if legacy_modules and cfg["jobs"]!="a03_people":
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
        check(cfg["mac"]["wake_us"]>0,"Invalid radio startup delay")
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
    if getattr(args,"monitor",None):
        args.monitor.guard()
    if getattr(args, "cancelled", None) and args.cancelled():
        raise RuntimeError("Simulation cancelled")


def make_scene(cfg,source=None):
    if source is not None:
        from environments.warehouse.people import adapt_schedule
        scene = adapt_schedule(cfg,source)
    elif cfg["jobs"] in ("a03_people","schedule"):
        from environments.warehouse.people import people_scene
        scene = people_scene(cfg)
    else:
        scene = plan(DEFAULT_DATA,cfg["fleet"],cfg["jobs"],cfg["people"],cfg["assets"],
                     parking_mode=(cfg.get("motion") or {}).get("parking","original"))
        configure(scene,cfg.get("motion"))
    attach(scene,cfg)
    radio = scene["radio_scene"]
    if cfg.get("schedule_id") in ("a2_base","a3_base","a5_base"):
        from environments.warehouse.usd_assets import hashes,tag_mount
        scene["usd_assets"] = hashes(scene["schedule"]["site"])
        x,y,z = tag_mount()
        radio["mounts"]["tag"] = [x,y,z-.9]
    radio["modules"] = {}
    for body in scene["tracks"]:
        truck = body.startswith("forklift")
        if truck and "schedule" in scene:
            from environments.warehouse.base import ROOF
            for i,(x,y,z) in enumerate(scene["schedule"].get("anchors_m",ROOF),1):
                radio["modules"][f"{body}_a{i}"] = dict(device=body,name=f"Anchor {i}",
                                                        mount_m=[x,y,z-.75])
            continue
        radio["modules"][body] = dict(device=body, name="Anchor 1" if truck else "Tag 1",
                                      mount_m=radio["mounts"]["front" if truck else "tag"])
    return scene


def experiment(cfg, args, output=None):
    monitor = getattr(args, "monitor", None) or Monitor(args)
    check_cancelled(args)
    check(args.radio=="matlab", "MATLAB is required for UWB ranging")
    check(not cfg.get("radio_profile") or args.channel!="ideal",
          "Choose --channel auto, los or nlos for a waveform profile")
    check(not cfg.get("propagation") or cfg.get("radio_profile") or cfg.get("mac"),
          "Propagation needs a radio profile or SINR MAC")
    check(not cfg.get("radio_profile") or cfg.get("mac"),"Packet receiver requires MAC")
    check(not (args.radio=="matlab" and args.channel!="ideal" and cfg.get("mac") and
               not cfg.get("radio_profile")),"Waveform MAC requires a receiver profile")
    concurrent = getattr(args,"concurrent_radio",False)
    temporal = getattr(args,"time_parallel",False) or concurrent
    modular = bool(cfg.get("system"))
    specs = {} if modular else resolve(cfg["modules"],cfg.get("graph"))
    receiver = engine(cfg,"transceiver").create if modular else ranging
    horizon = None
    if temporal:
        check(cfg.get("rt_events") and not getattr(args,"sensor_source",None)
              and len(cfg["seeds"])==len(cfg["policies"])==1
              and args.channel=="auto", "Time parallelism requires a single base condition with isolated slots")
        if concurrent:
            check(modular and getattr(args,"interactive",False) and
                  all(catalog("engines",d,"engine.py")[key].metadata.get("independent_sessions")
                      for d,key in cfg["system"]["engines"].items()),
                  "Concurrent radio requires independent hardware sessions")
        if modular and not concurrent and args.journal and not getattr(args,"window_parallel",False):
            from controller.horizon import capability
            system = cfg["system"]
            compatible = all(catalog("engines",d,"engine.py")[key].metadata.get("independent_sessions")
                             for d,key in system["engines"].items())
            app = program("controller",system["modules"]["controller"])
            independent = getattr(app._import("adapter").Adapter,"independent",None)
            wire_calendar = getattr(engine(cfg,"wired"),"independent",None)
            if (compatible and app.metadata.get("calendar") and independent
                    and independent(system["options"]) and wire_calendar and wire_calendar(system)):
                horizon = capability(cfg["firmware"])
        if getattr(args,"require_horizon",False):
            check(horizon,"Full horizon requires a fixed policy, a compatible deployment and a journal")
    people = cfg["jobs"] in ("a03_people","schedule")
    paired = bool(cfg["fleet"] and cfg["people"])
    live = getattr(args,"interactive",False)
    check(not people or live or (args.physics == "linear" and not args.remote and not args.view),
          "A03 People uses local scheduled motion. Select Isaac Sim in Replay.")
    sensors = getattr(args,"sensor_source",None)
    scene = sensors.scene if sensors else make_scene(cfg,getattr(args,"motion_source",None))
    if modular and not sensors:
        validate_site(cfg,scene)
    index = scene_index(scene) if scene["scene_id"] == "a03" else (None,{})
    if people:
        from environments.warehouse.people import PeopleTimeline
        index = PeopleTimeline(scene), index[1]
    window_type = Window
    if people:
        from environments.warehouse.people import MountedWindow
        window_type = MountedWindow
    if live or (sensors and cfg.get("interactive")):
        from controller.interactive import Control, LiveWindow
        if live:
            control = Control(scene,cfg["interactive"])
        window_type = LiveWindow
    timeline = index[0]
    p = {k:cfg[k] for k in ("fleet","people","jobs","start_s","assets")}
    p.update(scene_id=scene["scene_id"],radio_scene=scene["radio_scene"],view=args.view,motion=cfg.get("motion"))
    if live:
        p.update(interactive=cfg["interactive"],recorded_scene=scene)
    n = 60//cfg["rate_hz"]
    steps = cfg["seconds"]*cfg["rate_hz"]
    clock = dict(physics_hz=60,ticks_per_window=n,windows=steps)
    if cfg.get("rt_events"):
        clock.update(radio_trigger="firmware_tx",schedule_origin_ns=cfg["start_s"]*10**9,
                     controller_hz=cfg["rate_hz"])
    params = dict(clock=clock,profile=p,frame=FRAME,seed=cfg["seeds"][0])
    check(args.physics=="isaac" or not args.view,"--view requires Isaac Sim")
    remote = (args.remote,args.port) if args.remote else None
    run_id = "w"+uuid.uuid4().hex
    code = {f.relative_to(PROJECT).as_posix():fingerprint(f) for part in ("src","modules","engines","hardware")
            for f in sorted((PROJECT/part).rglob("*")) if f.suffix in (".py",".m",".json",".html")}
    meta = dict(config=cfg, scene_hash=digest(scene), source=scene["input_sha256"],
                modules={k:v.metadata for k,v in specs.items()}, clock=clock, code=code,
                physics=args.physics,radio=args.radio,channel=args.channel,receiver=args.receiver)

    if cfg.get("rt_events"):
        meta["execution"] = dict(mode="batch",input="sensors" if sensors else "physical",
                                 serial=getattr(args,"serial",False),rt_workers=getattr(args,"rt_workers",1))
        if live:
            meta["execution"].update(mode="interactive",input="worker")
        if temporal:
            meta["execution"]["concurrent_radio" if concurrent else "time_parallel"] = True
        if sensors:
            meta["execution"].update(source=sensors.identity,condition=args.condition)
            meta["radio"] = "recorded"
            clock["radio_trigger"] = "recorded_reports"
        elif getattr(args,"physical_meta",None):
            meta["execution"]["physical"] = args.physical_meta
    journal_view = args.desktop and args.journal and not args.camera
    visual = args.dashboard or (args.desktop and not journal_view) or args.record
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

    mode_name = args.physics+" / "+args.radio+" / "+args.channel if paired else "No UWB links"
    if cfg.get("rt_events"):
        mode_name = ("Batch / Recorded sensors (fixed traffic)" if sensors
                     else "Batch / "+mode_name+" / Sionna RT (TX events)")
        if live:
            mode_name = f"Interactive / {args.physics} / {args.actuation} / Sionna RT"
        mode_name += " / " + cfg.get("firmware",{}).get("host","recorded")
        plan = cfg["rt_events"].get("frequency_plan")
        if plan:
            from radio.device import FREQUENCY_MODELS
            mode_name += " / " + FREQUENCY_MODELS[plan["model"]]
            if plan["model"]=="subband":
                mode_name += f" ({len(plan['frequencies_hz'])})"
    path_hash = TraceHash()
    trace_hash = TraceHash()
    def write(value):
        if output is not None:
            output.write(encode(value)+b"\n")

    started = time.perf_counter()
    with ExitStack() as stack:
        from viewer.studio import options
        check_cancelled(args)
        measure = None
        receivers = []
        if paired and not sensors:
            count = getattr(args,"matlab_engines",None)
            if temporal and (count or 1)>=2:
                # Each receiver owns its session, cache and counters. On partial
                # startup failure, join all launches before closing their stacks.
                owners = [stack.enter_context(ExitStack()) for _ in range(count)]
                def start_receiver(owner):
                    return owner.enter_context(receiver(args.radio,args.channel,args.receiver,1))
                with ThreadPoolExecutor(count) as startup:
                    receivers = list(startup.map(start_receiver,owners))
                measure = receivers[0]
            else:
                measure = stack.enter_context(receiver(args.radio,args.channel,args.receiver,
                    1 if temporal else count,getattr(args,"uwb_gpu",False),getattr(args,"uwb_gpu_batch",False)))
                receivers = [measure]
        if paired and not sensors and cfg.get("rt_events"):
            measure.tracer = batch.Paths(cfg,scene,args,stack,code)
            if measure.tracer.source:
                meta["execution"]["channels"] = measure.tracer.source.identity
            if temporal:
                from controller.temporal import Timeline
                width = getattr(args,"matlab_batch_size",None) or 2
                pipeline = getattr(args,"pipeline",False)
                meta["execution"].update(scheduler="confirmed",pipeline=pipeline,matlab_batch_size=width)
                if horizon:
                    meta["execution"].update(horizon=horizon,scheduler="horizon")
                measure.temporal = Timeline(measure.tracer,receivers,stack,width,pipeline)
                measure.runtime["engines"] = len(receivers)
            measure.batch_slots = False
            measure.runtime.update(batch_slots=False,rt=measure.tracer.runtime)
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
            header = dict(run_id=run_id,manifest_id=mid,manifest=meta,scene=scene,options={} if modular else options(cfg["modules"]),mode=mode_name)
            journal = Journal(args.journal,args.resume,header,
                              background=getattr(args,"async_storage",False))
            stack.callback(journal.close)
            start = journal.start
            run_id = journal.header["run_id"]
            p["resume_step"] = start
        monitor.update("restore" if start else "initialize",run_id=run_id,manifest_id=mid,
                       total=steps,committed=start,computed=start,rate_hz=cfg["rate_hz"])
        write(dict(kind="open",run_id=run_id,manifest_id=mid,manifest=meta,events=scene["events"]))
        from hardware.deployment import Deployment
        if modular:
            from simulation.system import System as network_type
        elif sensors:
            network_type = batch.SensorNetwork
        elif cfg.get("rt_events"):
            network_type = Deployment
        else:
            from network.medium import Network as network_type
        networks = {f"{seed}/{mode}":network_type(cfg,specs,mode,seed,scene,stack,measure,args.channel)
                    for seed in cfg["seeds"] for mode in cfg["policies"]} if paired else {}
        if journal:
            journal.recover(networks,path_hash,trace_hash)
            if live:
                previous = journal.recover_live(control,n)
                if previous:
                    p["drive_state"] = journal.state["live"]["drive"]
                    window = LiveWindow(scene,previous,cfg["start_s"],index)
        check_cancelled(args)
        world = None
        if live and args.worker_target:
            from controller.registered import endpoint
            monitor.update("ssh")
            remote = stack.enter_context(endpoint(args.worker_target))
        if not people or live:
            monitor.update("connect")
            sock = stack.enter_context(connection(args.physics,remote))
            monitor.update("physics_start")
            world = Physics(sock,run_id,"sim",params,args.physics,mid,scene)
            stack.push(world.finish_session)
            if live and start:
                world.last = previous[-len(world.names):]
        if modular and not sensors:
            motion = engine(cfg,"physical").create(world,timeline,cfg["start_s"],n,sensors)
        else:
            motion = (batch.WorkerMotion(world) if world else
                      batch.RecordedMotion(timeline,cfg["start_s"],n,sensors))
        # Only the remote ACK can run concurrently with checkpoint preparation.
        # Never advance or make a step durable before that ACK succeeds.
        ack_pool = stack.enter_context(ThreadPoolExecutor(1)) if live and remote else None
        ack_wait = 0.
        latencies = []
        cost = dict(physics=0.,radio_and_policy=0.,commit=0.,storage=0.)
        ready = time.perf_counter()
        if horizon:
            from controller.horizon import Horizon
            net, = networks.values()
            net.horizon = Horizon(net,journal,lambda:check_cancelled(args),getattr(args,"viewer_run",False))
            monitor.update("schedule")
            net.horizon.report = monitor.update
            stack.callback(net.horizon.close)
            net.horizon.prepare(start,steps)
            cost["schedule"] = measure.temporal.stats["planning_s"]
            cost["staged_radio"] = measure.temporal.stats["radio_s"]
        monitor.update("record")
        ping_max = ping_total = world.heartbeat(start) if world else 0.
        ping_count = 1
        tx_before = sum(net.stats["transmissions"] for net in networks.values())
        for k in range(start,steps):
            check_cancelled(args)
            if horizon:
                net.horizon.advance(k)
            if world and k>start and (k-start)%cfg["rate_hz"]==0:
                ping = world.heartbeat(k)
                ping_count += 1
                ping_total += ping
                ping_max = max(ping_max,ping)
            a,b = boundary(k*n,60),boundary((k+1)*n,60)
            ctx = dict(run_id=run_id,step_id=k,t0_ns=a,t1_ns=b)
            tic = time.perf_counter()
            rows = motion.advance(ctx,control.current if live else {})
            arrived = time.perf_counter()
            cost["physics"] += arrived-tic
            t = cfg["start_s"]+k*n/60
            window = window_type(scene,rows,cfg["start_s"],index) if paired else None
            if live:
                cargo = window.cargo(t)
                for tracer in measure.tracer.workers:
                    tracer.live = window
                control.observe(window.rows,world.applied)
            else:
                cargo = motion.observed["cargo"] if sensors else timeline.cargo(t)
            decisions = batch.decisions(networks,ctx,window,args,measure,motion.observed)
            if live:
                signals = control.next(ctx,decisions)
            if not horizon:
                monitor.update(computed=k+1)
            decided = time.perf_counter()
            cost["radio_and_policy"] += decided-arrived
            if ack_pool:
                pending_ack = ack_pool.submit(motion.commit)
            else:
                motion.commit()
            ack = time.perf_counter()
            cost["commit"] += ack-decided
            path_hash.update(encode(rows))
            trace_hash.update(encode(decisions))
            row = dict(kind="step",**ctx,scene_s=t,cargo=cargo,poses=rows,results=decisions)
            if cfg.get("fidelity") and not sensors:
                # Evaluation stays outside firmware, controller and server inputs.
                from radio.fidelity import evidence
                row["physical_evidence"] = evidence(measure.tracer.workers[0],window,live)
            if live:
                row["actuation"] = dict(applied=world.applied,issued=control.current,risks=signals)
            elif sensors and "actuation" in motion.observed:
                row["actuation"] = motion.observed["actuation"]
            if cfg.get("motion"):
                row["motion"] = audit_motion(rows,cargo,cfg["motion"],60,scene["grid"],
                                              lambda tick: timeline.cargo(cfg["start_s"]+tick/60))
            if journal:
                if live:
                    journal.commit(row,networks,path_hash,trace_hash,
                                   live_state=control.checkpoint(world.drive_state),
                                   ack=pending_ack if ack_pool else None)
                    ack_wait += journal.ack_wait
                else:
                    journal.commit(row,networks,path_hash,trace_hash)
            elif visual:
                retain(frame_of(row))
            monitor.update(committed=k if journal and getattr(journal,"pending",None) else k+1)
            write(row)
            recorded = time.perf_counter()
            cost["storage"] += recorded-ack
            latencies.append((recorded-tic)*1000)
            if getattr(args, "viewer_run", False) and (k+1 == steps or k % cfg["rate_hz"] == 0):
                print(f"STEP {k+1} {steps}", flush=True)
        if journal:
            flush_at = time.perf_counter()
            journal.flush()
            cost["storage"] += time.perf_counter()-flush_at
        monitor.update(committed=steps)
        cost["commit"] += ack_wait
        cost["storage"] -= ack_wait
        if horizon:
            cost["staged_radio"] = measure.temporal.stats["radio_s"]
        elapsed = time.perf_counter()-ready
        summary = dict(timing=timing(cfg),runtime=meta["runtime"],run_id=run_id,manifest_id=mid,path_sha256=path_hash.hexdigest(),
                       decisions_sha256=trace_hash.hexdigest(),steps=steps,actors=len(scene["tracks"]),
                       tasks=len(scene["events"]),completed=sum(e["dropped_s"]<=cfg["start_s"]+cfg["seconds"]
                                                                for e in scene["events"]),
                       crossings=scene.get("crossings",{}),
                       planned_end_s=scene["duration_s"],worker_retries=world.rpc.retries if world else 0,
                       startup_s=ready-started,execution_s=elapsed,windows_per_s=(steps-start)/max(elapsed,1e-9),
                       resumed_at=start,heartbeat_count=ping_count if world else 0,max_ping_ms=ping_max,
                       runs={label:net.summary() for label,net in networks.items()})
        if live:
            summary["interactive"] = control.summary(window,scene["events"])
            summary["completed"] = summary["interactive"]["completed"]
        summary["performance"] = dict(session_windows=steps-start,seconds=cost,
            simulation_speed=(steps-start)/cfg["rate_hz"]/max(elapsed,1e-9),
            packet_calls=dict(measure.calls) if hasattr(measure,"calls") else None,
            packet_cache=measure.cache_info()._asdict() if hasattr(measure,"cache_info") else None,
            transport="tls" if remote else "local",ping_mean_ms=ping_total/ping_count)
        if journal:
            summary["performance"]["journal"] = dict(journal.profile)
        if latencies:
            latencies.sort()
            summary["performance"]["window_ms"] = {
                name:latencies[(len(latencies)*q-1)//100] for name,q in (("p50",50),("p95",95),("max",100))}
        if ack_pool:
            summary["performance"]["ack_wait_s"] = ack_wait
        if cfg.get("rt_events"):
            summary["firmware"] = cfg.get("firmware")
            summary["rt_events"] = cfg["rt_events"]
            if plan:
                summary["frequency_plan"] = plan
        summary["performance"]["async_storage"] = getattr(args,"async_storage",False)
        summary["performance"]["decision_s"] = sum(n.decision_s for n in networks.values())
        if getattr(measure,"profile",None) is not None:
            summary["performance"]["matlab"] = dict(measure.profile)
        if getattr(measure,"tracer",None):
            summary["performance"]["rt"] = dict(measure.tracer.profile)
        if temporal:
            measure.temporal.summary(summary["performance"])
            summary["performance"]["scheduling"] = "interactive_window" if concurrent else horizon or "window"
        if cfg.get("firmware") and not sensors:
            perf = summary["performance"]
            total_tx = sum(net.stats["transmissions"] for net in networks.values())-tx_before
            perf["committed_tx_per_s"] = total_tx/max(elapsed,1e-9)
            if horizon:
                perf["temporal"]["control_hz"] = cfg["rate_hz"]
            elif not temporal:
                perf["scheduling"] = "interactive" if live else "sequential"
        if sensors:
            if cfg.get("interactive"):
                summary["completed"] = sensors.end["completed"]
            check(path_hash.hexdigest()==sensors.end["path_sha256"], "Recorded pose stream changed")
            for run in summary["runs"].values():
                reference = sensors.end["runs"][args.condition]
                if not getattr(args,"server_program",None):
                    check(run["delivered"]==reference["delivered"],"Recorded delivery count mismatch")
                if modular:
                    # This run evaluates recorded inputs. The receiver and network
                    # did not run again, so retain their measured counters verbatim.
                    measured = deepcopy(reference)
                    for key in ("mj_per_hour","mj_per_success","success_rate"):
                        if key in reference["evaluation"]:
                            run["evaluation"][key] = reference["evaluation"][key]
                    measured.update(recorded_radio=True,evaluation=run["evaluation"],delivered=run["delivered"])
                    run.update(measured)
                else:
                    for key in ("energy_mj","collision","retries"):
                        run[key] = reference[key]
        if journal:
            check_cancelled(args)
            monitor.guard(force=True)
            if getattr(args, "audit_run", False):
                from storage.journal import audit_journal
                monitor.update("audit")
                audited = audit_journal(args.journal)
                check(audited["steps"]==steps and audited["path_sha256"]==summary["path_sha256"]
                      and audited["decisions_sha256"]==summary["decisions_sha256"]
                      and journal.db.execute("PRAGMA integrity_check").fetchall()==[("ok",)],
                      "Pre-finalization audit failed")
                check_cancelled(args)
            monitor.update("finalize")
            journal.finish(summary)
            monitor.update("shutdown")
            if visual:
                for k in range(steps):
                    retain(at(journal.db,k))
    write(dict(kind="close",**summary))
    if output is not None:
        output.flush()
    if visual:
        from viewer.studio import export, save_record
        data = dict(scene=scene,frames=frames,summary=summary,config=cfg,options={} if modular else options(cfg["modules"]),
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
        if args.desktop and not journal_view:
            from viewer.desktop import show
            show(data)
    if journal_view:
        from viewer.library import show, open_record
        show(lambda: open_record(args.journal), args.journal)
    return summary


def launch(args):
    if args.audit_data:
        return audit(DEFAULT_DATA)
    if args.validate_links:
        return validate_links(args.validate_links)
    with ExitStack() as inputs:
        args = copy(args)
        args.monitor = inputs.enter_context(Monitor(args))
        args.monitor.guard(force=True)
        cfg = settings(args.warehouse)
        if getattr(args,"batch",None):
            cfg = batch.prepare(args,cfg,inputs)
        if getattr(args,"experiment_seed",None) is not None:
            check(not getattr(args,"sensor_source",None),"Sensor seed is immutable")
            cfg["seeds"] = [args.experiment_seed]
        if getattr(args,"server_program",None):
            from core.domains import program
            check(getattr(args,"sensor_source",None) and cfg.get("system"),"Expected a modular recording")
            system = cfg["system"]
            app = program("server",args.server_program).metadata
            controller = program("controller",system["modules"]["controller"]).metadata
            check(system["engines"]["server"] in app["engines"] and app.get("checkpoint")
                  and controller["topics"]==app["topics"],"Incompatible recorded server input")
            system["modules"]["server"] = args.server_program
        return _launch(args,cfg)


def _launch(args,cfg):
    sensors = getattr(args,"sensor_source",None)
    if getattr(args, "schedule", None):
        from environments.warehouse.people import select_schedule
        check(cfg["jobs"] == "a03_people","Use the a03_people.json radio configuration for a saved schedule")
        select_schedule(cfg,args.schedule)
    if getattr(args, "storage", None):
        check(cfg["jobs"] == "a03_people", "Storage policy requires A03 People")
        cfg["storage"] = args.storage
    for key in ("start_s","seconds"):
        value = getattr(args,key,None)
        if value is not None:
            check(0 <= value <= 86400 and (key != "seconds" or value > 0), "Invalid run interval")
            cfg[key] = value
    if cfg.get("schedule_id") and args.seconds is None and not sensors:
        cfg["seconds"] -= cfg["start_s"]
        check(cfg["seconds"] > 0,"Start time is outside the schedule")
    if not sensors and cfg["jobs"] in ("a03_people","schedule") and cfg["fleet"] and cfg["people"]:
        # Use the selected schedule, not the single-pair demo's motion or metal screen.
        profile = settings(DEFAULT.with_name("dwm3001cdk.json"),legacy_modules=False)
        if cfg.get("schedule_id") in ("a2_base","a3_base","a5_base"):
            selection = getattr(args,"system",None)
            name = json.loads(selection).get("profiles",{}).get("uwb","dwm3001cdk") if selection else "dwm3001cdk"
            card = catalog("hardware","uwb").get(name)
            check(card is not None,"Unknown UWB hardware")
            for key in ("device","radio_profile","mac","energy"):
                profile[key] = deepcopy(card.metadata[key])
            from radio.device import configure as configure_device
            configure_device(profile)
        for key in ("device","propagation","radio_profile","mac","energy"):
            cfg[key] = profile[key]
        cfg["propagation"]["planes"] = [p for p in cfg["propagation"]["planes"] if p["axis"] == 2]
        for plane in cfg["propagation"]["planes"]:
            plane["span_m"] = [[0,cfg.get("width_m",97.9)],[0,cfg.get("height_m",68.2)]]
        cfg["mac"]["parallel_limit"] = 1
    seen = set()
    for assignment in getattr(args, "assign", []):
        role, _, name = assignment.partition("=")
        check(role in cfg["modules"] and name and role not in seen, "Invalid module assignment")
        cfg["modules"][role] = name
        seen.add(role)
    if seen:
        check(not cfg.get("system") and (sensors or cfg.get("schedule_id") not in ("a2_base","a3_base","a5_base")),
              "Base recordings use system programs instead of --assign")
        resolve(cfg["modules"], cfg.get("graph"))
    mode = getattr(args, "sensing", None)
    if mode:
        cfg["policies"] = ["fixed", "adaptive"] if mode == "both" else [mode]
    if getattr(args,"uwb_gpu",False):
        check("device" in cfg,"--uwb-gpu requires a DWM3001CDK scenario")
    if getattr(args,"dwm_channel",None):
        from radio.device import configure as configure_device
        check("device" in cfg,"--dwm-channel requires a DWM3001CDK scenario")
        cfg["device"]["channel"] = args.dwm_channel
        configure_device(cfg)
    if not sensors and cfg.get("schedule_id") in ("a2_base","a3_base","a5_base"):
        check(args.channel=="auto","Event RT uses the actual scene. Select --channel auto.")
        from hardware.firmware import configure as configure_firmware
        configure_firmware(cfg,args)
        prepare(cfg,args)
        cfg.pop("graph",None)
        cfg["modules"] = {}
        if len(cfg["policies"])==1:
            period = timing(cfg)["periods"]["fixed"] if cfg["policies"]==["fixed"] else 0
            cfg["system"]["options"].setdefault("period_windows",period)
        cfg["system"]["options"].setdefault("server_ns",0)
        from radio.device import frequency_plan
        from radio.rt_options import selected
        plan = frequency_plan(cfg["device"]["channel"],cfg["propagation"]["carrier_hz"],
                              getattr(args,"frequency_model",None) or "center",getattr(args,"subbands",None))
        cfg["rt_events"] = dict(pattern="cdk-proxy",frequency_plan=plan,**selected(args))
        if getattr(args,"fidelity",None)=="detailed":
            from radio.fidelity import settings as physical_settings
            cfg["fidelity"] = physical_settings(cfg,args)
        cfg["propagation"] = dict(mode="sionna",planes=[],carrier_hz=cfg["propagation"]["carrier_hz"])
    if getattr(args,"interactive",False):
        check(len(cfg["policies"])==len(cfg["seeds"])==1 and cfg.get("rt_events") and args.journal
              and not (args.reuse_channels or args.time_parallel),
              "Interactive requires one live condition")
        cfg["interactive"] = dict(policy=args.actuation,ramp_ticks=getattr(args,"brake_ticks",None) or 30,model="kinematic-route-v1",checkpoint=1)
    if args.plan_only:
        scene = sensors.scene if sensors else make_scene(cfg,getattr(args,"motion_source",None))
        preview = dict(hash=digest(scene),events=scene["events"],planned_end_s=scene["duration_s"],
                       crossings=scene.get("crossings",{}))
        if cfg.get("rt_events",{}).get("frequency_plan"):
            preview["frequency_plan"] = cfg["rt_events"]["frequency_plan"]
            preview["rt_events"] = cfg["rt_events"]
        if cfg.get("system"):
            from simulation.system import System
            preview.update(system=cfg["system"],links=validate_site(cfg,scene))
            with ExitStack() as stack:
                deployment = System(cfg,{},cfg["policies"][0],cfg["seeds"][0],scene,stack,None,args.channel)
                preview["deployment"] = deployment.describe()
        return preview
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
            except (ConnectionError,TimeoutError,ssl.SSLEOFError,ssl.SSLZeroReturnError):
                if attempt>=args.reconnect or not args.journal.is_file():
                    raise
                check_cancelled(args)
                # Never replay a finalized run after a late shutdown failure.
                from storage.journal import read_db, read_header
                from contextlib import closing
                with closing(read_db(args.journal)) as db:
                    if read_header(db)[1] is not None:
                        raise
                if getattr(args,"monitor",None):
                    args.monitor.update("reconnect",attempt=attempt+2)
                args.resume = True
                time.sleep(min(5.,.25*2**min(attempt,5)))
