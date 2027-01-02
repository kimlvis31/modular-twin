"""Controller CLI. Open the desktop home page when called without arguments."""

import argparse
from contextlib import nullcontext
from copy import deepcopy
import json
import hashlib
from pathlib import Path
import platform
import sqlite3
import sys
import uuid

from core.registry import discover
from controller.session import Physics
from controller.connection import connection
from common.contracts import SCENE_HASH
from common.version import VERSIONS, worker_signature
from radio.ranging import ranging
from core.engine import run
from common.protocol import check, digest, encode, unique
from radio.profile import Allocator, Evaluation, Radio, SCHEMAS, compile_profile

ROOT = Path(__file__).resolve().parents[1]


def arguments(argv=None):
    p = argparse.ArgumentParser()
    action = p.add_mutually_exclusive_group()
    action.add_argument("--viewer", action="store_true", help="Open the desktop application")
    action.add_argument("--check", action="store_true", help="Check the interpreter only")
    p.add_argument("--viewer-run", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--assign", action="append", default=[], metavar="ROLE=MODULE",
                   help="Override one module assignment for --warehouse")
    p.add_argument("--sensing", choices=["fixed", "adaptive", "both"],
                   help="Select warehouse sensing conditions")
    action.add_argument("--list-modules", action="store_true")
    action.add_argument("--simulate", action="store_true")
    action.add_argument("--compare", action="store_true", help="run fixed then adaptive")
    action.add_argument("--export-physical",action="store_true",help="Save a lossless base motion recording")
    action.add_argument("--batch",choices=("physical","sensors"),help="Simulate from a physical or sensor recording")
    p.add_argument("--system",help="System configuration as JSON or @file")
    p.add_argument("--firmware",help="Firmware deployment under modules/firmware/")
    p.add_argument("--anchor-firmware",help="Override the anchor program")
    p.add_argument("--tag-firmware",help="Override the tag program")
    p.add_argument("--baud",type=int,help="Host UART baud rate")
    p.add_argument("--condition",help="Source seed/policy for a multi-condition sensor recording")
    p.add_argument("--input", type=Path, help="Read-only physical SQLite or complete event journal")
    p.add_argument("--reuse-channels", type=Path, help="Reuse matching absolute-time paths from a completed run")
    p.add_argument("--async-storage",action="store_true",help="Overlap one SQLite transaction with the next Batch window")
    p.add_argument("--worker-target",help="Start one registered Isaac worker via its SSH alias")
    p.add_argument("--interactive",action="store_true",
                   help="Drive a base schedule in lockstep using the physics worker")
    p.add_argument("--fidelity",choices=("baseline","detailed"),default="baseline")
    p.add_argument("--iq-events",metavar="BEGIN_NS:END_NS",help="Capture evaluated waveforms in a run-relative TX interval")
    p.add_argument("--brake-ticks",type=int,help="Kinematic ramp duration at 60 Hz")
    p.add_argument("--cargo-material",choices=("wood","chipboard","plywood"),help="ITU payload sensitivity case")
    p.add_argument("--actuation",choices=("risk","observe"),
                   help="Brake on high risk or monitor the same route without intervention")
    p.add_argument("--concurrent-radio",action="store_true",
                   help="Overlap independent radio work inside the current Interactive window")
    p.add_argument("--pipeline",action="store_true",help="Overlap independent confirmed radio work")
    p.add_argument("--time-parallel",action="store_true",help="Schedule independent reservations across the fixed horizon or within adaptive windows")
    p.add_argument("--window-parallel",action="store_true",help="Keep the window-local scheduler for comparison")
    p.add_argument("--require-horizon",action="store_true",help="Reject any fallback to window-local execution")
    p.add_argument("--serial", action="store_true", help="Sequential condition reference")
    from radio.device import FREQUENCY_MODELS, MAX_SUBBANDS
    p.add_argument("--frequency-model",choices=tuple(FREQUENCY_MODELS),
                   help="Sionna RT frequency evaluation for physical base scenarios (default center)")
    p.add_argument("--subbands",type=int,metavar="N",help="Equal-width intervals for the subband model")
    p.add_argument("--rt-workers", type=int, choices=range(1,9), default=None, help="Independent CUDA scenes")
    action.add_argument("--rt-capture",action="store_true",help="Run the base schedule MAC and record actual TX events")
    p.add_argument("--site",choices=("a2_base","a3_base","a5_base"),help="Base site for export or event simulation")
    p.add_argument("--output",type=Path,help="New SQLite recording or event journal")
    action.add_argument("--warehouse", type=Path, nargs="?", const=ROOT/"scenarios/warehouse/a03.json")
    action.add_argument("--replay", type=Path, help="Open a SQLite journal or legacy .mtr recording")
    action.add_argument("--render-run",type=Path,help="Render committed SQLite frames to --record")
    action.add_argument("--watch-run",type=Path,help="Watch the latest committed SQLite frame via Isaac")
    p.add_argument("--first",type=int,default=0,help="First step in SQLite replay")
    p.add_argument("--count",type=int,help="Window count for a bounded replay or export")
    p.add_argument("--mp4",type=Path,help="Encode selected windows from --render-run")
    p.add_argument("--parquet",type=Path,help="Export all per-link metrics from --render-run")
    p.add_argument("--journal",type=Path,help="Store committed windows and recoverable state in SQLite")
    p.add_argument("--resume",action="store_true")
    p.add_argument("--run-log",type=Path,help="Create an exclusive JSONL progress and resource log")
    p.add_argument("--audit-run",action="store_true",help="Check integrity before finalizing a journal")
    p.add_argument("--journal-limit-mib",type=int,help="Stop at a safe boundary near this DB + WAL + SHM threshold")
    p.add_argument("--reserve-mib",type=int,default=0,help="Stop when less disk space remains")
    p.add_argument("--reconnect",type=int,default=0,help="Bounded retries after worker connection loss")
    action.add_argument("--compare-receivers",action="store_true",help="DWM matched waveform benchmark")
    action.add_argument("--fit-materials",type=Path,help="Fit DWM3001CDK material corrections from isolated paths")
    action.add_argument("--bern",type=Path,help="Evaluate TWR-CLOUD-Bern 40-agents.json")
    p.add_argument("--dwm-channel",type=int,choices=(5,9),help="Override DWM3001CDK channel")
    action.add_argument("--verify-journal",type=Path,help="Check every committed SQLite step and request")
    action.add_argument("--audit-data", action="store_true")
    action.add_argument("--a03-hour", action="store_true", help="Replay only the first 66 A03 warehouse orders")
    action.add_argument("--a03-people", type=Path, help="Create pedestrian replays and comparison.csv in FOLDER")
    action.add_argument("--site-hour", choices=("A02","A05"), help="Build a local site replay from its first hour of requests")
    action.add_argument("--replay-hour", type=Path, help="Open a saved warehouse hour folder in the desktop viewer")
    p.add_argument("--hour-output", type=Path, help="New folder for the USD animation and ledgers")
    action.add_argument("--validate-links", type=Path)
    p.add_argument("--schedule", choices=("a2_base","a3_base","a5_base","a02_hour","a03_hour","a05_hour","a03_people/COL","a03_people/CTD"),
                   help="Run the saved schedule from outputs for its full duration by default")
    from radio.rt_options import add_arguments, validate
    add_arguments(p)
    p.add_argument("--storage", choices=("COL","CTD"), help="A03 People storage policy")
    p.add_argument("--start-s", type=int, help="Warehouse schedule offset in seconds")
    p.add_argument("--seconds", type=int, help="Recorded warehouse duration in seconds")
    p.add_argument("--plan-only", action="store_true")
    p.add_argument("--dashboard", type=Path)
    p.add_argument("--desktop", action="store_true", help="Open the native viewer after the warehouse run")
    p.add_argument("--record", type=Path, help="Save a full .sqlite journal or export a legacy .mtr")
    p.add_argument("--camera", action="store_true", help="Capture Isaac Sim frames for replay")
    p.add_argument("--view", action="store_true", help="Render warehouse playback in Isaac Sim")
    p.add_argument("--scenario", type=Path, default=ROOT / "docs/uwb.scenario.json")
    p.add_argument("--physics", choices=VERSIONS, default="linear")
    p.add_argument("--uwb-gpu",action="store_true",
                   help="Use the local GPU for DWM3001CDK receiver FFTs (experimental)")
    p.add_argument("--uwb-gpu-batch",action="store_true",
                   help="Group independent DWM3001CDK GPU receiver FFTs within one phase (experimental)")
    p.add_argument("--matlab-batch-size",type=int,choices=(1,2,4,8),
                   help="Maximum grants per MATLAB call in parallel radio groups")
    p.add_argument("--matlab-engines",type=int,choices=range(1,9),
                   help="Local MATLAB sessions for independent warehouse packets (default 1)")
    p.add_argument("--radio", choices=["matlab"], default="matlab", help=argparse.SUPPRESS)
    p.add_argument("--channel", choices=["los", "nlos", "auto", "ideal"],
                   help="The legacy ideal timing fixture is unavailable for site runs")
    p.add_argument("--receiver", choices=["peak", "early", "adaptive"], default="peak")
    p.add_argument("--policy", choices=["adaptive", "fixed"])
    p.add_argument("--delay-ms", type=int, default=5)
    p.add_argument("--drop-every", type=int, default=0)
    p.add_argument("--remote", metavar="HOST")
    p.add_argument("--port", type=int, default=5607)
    p.add_argument("--trace", type=Path, help="create a new evaluation-only JSONL file")
    args = p.parse_args(argv)
    rt_options = validate(p,args)
    if args.fidelity=="detailed":
        if not (args.batch=="physical" or (args.warehouse and args.schedule in ("a2_base","a3_base","a5_base"))):
            p.error("Detailed diagnostics require a physical base schedule")
        if args.brake_ticks is not None and (not args.interactive or not 1<=args.brake_ticks<=600):
            p.error("--brake-ticks requires Interactive and 1..600 ticks")
    elif any(v is not None for v in (args.iq_events,args.brake_ticks,args.cargo_material)):
        p.error("Select --fidelity detailed for physical diagnostics")
    if args.frequency_model and not (args.batch=="physical" or args.rt_capture or
            (args.warehouse and args.schedule in ("a2_base","a3_base","a5_base"))):
        p.error("--frequency-model requires a physical base schedule")
    if args.subbands is not None and (args.frequency_model!="subband" or not 1<=args.subbands<=MAX_SUBBANDS):
        p.error(f"--subbands requires --frequency-model subband and 1..{MAX_SUBBANDS} intervals")
    base = args.batch=="physical" or args.rt_capture or (args.warehouse and args.schedule in ("a2_base","a3_base","a5_base"))
    if any(x is not None for x in (args.firmware,args.tag_firmware,args.anchor_firmware,args.baud)) and not base:
        p.error("Firmware requires a physical base site")
    if args.system:
        if not base:
            p.error("--system requires a physical base schedule")
        if args.system.startswith("@"):
            args.system = Path(args.system[1:]).read_text(encoding="utf-8-sig")
        try:
            config = json.loads(args.system)
            period = config.get("options",{}).get("period_windows")
        except (ValueError,AttributeError):
            p.error("Expected a system JSON object with an optional options object")
        if period is not None:
            if type(period) is not int or period<0:
                p.error("Expected a nonnegative integer grant period")
            args.sensing = "fixed" if period else "adaptive"
    if args.baud is not None and args.baud<=0:
        p.error("Invalid UART speed")
    if base and args.channel not in ("auto",None):
        p.error("Physical sites require --channel auto")
    if base and args.sensing is None:
        args.sensing = "fixed"
    if args.worker_target and (not args.interactive or args.remote or args.physics!="isaac"):
        p.error("--worker-target requires Interactive with --physics isaac and no --remote")
    if args.actuation and not args.interactive:
        p.error("--actuation requires --interactive")
    if args.concurrent_radio and (not args.interactive or args.serial or args.uwb_gpu or args.uwb_gpu_batch):
        p.error("--concurrent-radio requires Interactive and CPU MATLAB sessions")
    if args.interactive:
        if (args.schedule not in ("a2_base","a3_base","a5_base") or not args.warehouse
                or not args.journal or args.sensing=="both" or args.batch or args.rt_capture
                or args.reuse_channels or args.time_parallel
                or (not args.concurrent_radio and (args.rt_workers not in (None,1) or args.matlab_engines not in (None,1)))
                or args.desktop or args.camera or args.record or args.dashboard or args.plan_only):
            p.error("Interactive requires a single base schedule and a journal. "
                    "Use one policy and one worker without precomputation.")
        args.sensing = args.sensing or "fixed"
        args.actuation = args.actuation or "risk"
    if args.interactive and (args.window_parallel or args.require_horizon):
        p.error("Interactive cannot select a Batch scheduler")
    if args.window_parallel or args.require_horizon:
        if args.window_parallel and args.require_horizon:
            p.error("Select only one parallel scheduling scope")
        args.time_parallel = True
    if (base and not args.interactive and args.sensing=="fixed" and
            (args.journal or args.rt_capture or args.batch=="physical") and not args.serial and
            not args.uwb_gpu and not args.uwb_gpu_batch and not args.plan_only):
        args.time_parallel = True
    if args.rt_workers is None:
        args.rt_workers = 2 if args.time_parallel else 1
    if args.async_storage and not (args.batch or args.rt_capture or (args.schedule and not args.interactive and args.journal)):
        p.error("--async-storage requires a Batch journal or --rt-capture")
    if args.condition and args.batch!="sensors":
        p.error("--condition selects the source for --batch sensors")
    if args.export_physical:
        if not args.site or not args.output or args.input or args.reuse_channels or args.resume:
            p.error("Use --export-physical --site a3_base --output FILE")
    elif args.batch:
        if not args.input or not args.output or args.site or args.schedule or args.journal or args.storage:
            p.error("Use --batch physical|sensors --input FILE --output NEW_FILE")
        if args.batch=="sensors" and (args.channel not in (None,"auto") or args.seconds is not None or args.start_s is not None or
                args.dwm_channel or rt_options or args.reuse_channels or args.uwb_gpu or
                args.uwb_gpu_batch or args.matlab_engines or args.rt_workers>1 or args.serial):
            p.error("Sensor input preserves its entire recorded interval and radio configuration")
        args.warehouse = ROOT/"scenarios/warehouse/a03_people.json"
        args.journal = args.output
    elif args.rt_capture:
        if args.schedule or args.journal or args.storage or not args.output:
            p.error("Use --rt-capture --site a3_base --output FILE and optional --start-s/--seconds")
        args.warehouse = ROOT/"scenarios/warehouse/a03_people.json"
        args.schedule = args.site or "a3_base"
        args.journal = args.output
        if args.seconds is None:
            args.seconds = 1
    elif args.output or args.site:
        p.error("Use --export-physical, --rt-capture or --batch with --output")
    if (args.input and not args.batch) or ((args.reuse_channels or args.serial or args.rt_workers>1)
            and not (args.batch=="physical" or args.rt_capture or args.schedule in ("a2_base","a3_base","a5_base"))):
        p.error("Select a base communication run for RT options and --batch for --input")
    if args.concurrent_radio:
        args.pipeline = True
    if (args.pipeline or args.matlab_batch_size) and not (args.time_parallel or args.concurrent_radio):
        p.error("Pipeline and receiver grouping require --time-parallel")
    engine_limit = 8
    if (args.time_parallel or args.concurrent_radio) and (not (args.batch=="physical" or args.rt_capture or
            args.schedule in ("a2_base","a3_base","a5_base")) or args.serial or args.sensing=="both"
            or args.uwb_gpu_batch or args.uwb_gpu or (args.matlab_engines or 1)>engine_limit):
        p.error(f"--time-parallel requires one base policy, 1-{engine_limit} CPU MATLAB engines and no --serial")
    if args.serial and args.rt_workers>1:
        p.error("Use a single RT worker for the serial reference")
    if args.uwb_gpu_batch:
        args.uwb_gpu = True
    if args.uwb_gpu and not args.warehouse:
        p.error("Use --uwb-gpu with --warehouse")
    if args.matlab_engines and not args.warehouse:
        p.error("Use --matlab-engines with --warehouse")
    if args.schedule and (not args.warehouse or args.storage):
        p.error("Use --schedule with --warehouse and without --storage")
    if rt_options and not (args.batch=="physical" or args.schedule in ("a2_base","a3_base","a5_base")):
        p.error("RT options require a base schedule or Batch physical input")
    if args.channel is None:
        args.channel = "auto" if args.warehouse else "los" if args.compare or args.simulate else "ideal"
    if (args.assign or args.sensing) and not args.warehouse:
        p.error("--assign and --sensing require --warehouse")
    if args.compare_receivers or args.bern or args.fit_materials:
        args.dwm_channel = args.dwm_channel or 5
    elif args.dwm_channel and not args.warehouse:
        p.error("Select a DWM3001CDK experiment with --dwm-channel")
    if (args.storage or args.seconds is not None or args.start_s is not None) and not args.warehouse:
        p.error("Use --storage, --seconds and --start-s with --warehouse")
    if args.warehouse and args.record and args.record.suffix.lower() in (".sqlite",".db"):
        if args.journal:
            p.error("Specify a single SQLite recording path")
        args.journal, args.record = args.record, None
    if args.reserve_mib<0 or (args.journal_limit_mib is not None and args.journal_limit_mib<=0):
        p.error("Invalid storage threshold")
    if (args.run_log or args.audit_run or args.reserve_mib or args.journal_limit_mib) and not args.journal:
        p.error("Run monitoring requires an explicit journal")
    if args.run_log and (args.run_log.suffix.lower()!=".jsonl" or
                         any(path and args.run_log.resolve()==path.resolve()
                             for path in (args.trace,args.record,args.dashboard,args.journal))):
        p.error("Select a separate .jsonl run log")
    if (args.resume or args.reconnect) and (not args.journal or args.trace):
        p.error("Recovery requires --journal without --trace")
    if args.reconnect<0 or (args.journal and (not args.warehouse or args.plan_only)):
        p.error("Use nonnegative --reconnect and --journal with a warehouse simulation")
    if args.first<0 or (args.count is not None and args.count<=0):
        p.error("Select a nonnegative start step and a positive count")
    if (args.mp4 or args.parquet) and not args.render_run:
        p.error("--mp4 and --parquet require --render-run DB")
    if args.render_run or args.watch_run:
        if (int(bool(args.render_run))!=sum(bool(x) for x in (args.record,args.mp4,args.parquet))
                or args.camera or args.desktop or args.view or args.trace or args.dashboard or args.plan_only):
            p.error("Use --render-run DB with one of --record, --mp4 or --parquet, or --watch-run DB")
        if args.parquet and (args.first or args.count):
            p.error("Parquet exports cover the whole run")
        return args
    if args.a03_hour or args.replay_hour or args.a03_people or args.site_hour:
        if not (args.a03_hour or args.site_hour) and args.hour_output:
            p.error("--hour-output requires --a03-hour or --site-hour")
        if (args.camera or args.dashboard or args.record or args.view or args.trace or args.plan_only
                or args.physics != "linear" or args.policy or args.remote
                or args.channel != "ideal" or args.drop_every):
            p.error("Use a warehouse replay builder with --desktop and/or --hour-output, or --replay-hour FOLDER alone.")
        return args
    if args.hour_output:
        p.error("--hour-output requires --a03-hour or --site-hour")
    if (args.desktop or args.record) and (not args.warehouse or args.plan_only):
        p.error("--desktop and --record require a warehouse run")
    if args.desktop and args.physics == "isaac":
        args.camera = True
    if args.camera and (not args.warehouse or args.physics != "isaac" or args.plan_only
                        or not (args.dashboard or args.desktop or args.record)):
        p.error("--camera requires --warehouse --physics isaac and --desktop, --record or --dashboard")
    if args.delay_ms < 0 or args.drop_every < 0 or (args.policy and args.compare):
        p.error("Use nonnegative delay/drop values and only one policy selection")
    if (args.channel == "auto" or args.dashboard or args.view or args.plan_only) and not args.warehouse:
        p.error("Use --warehouse for these options")
    if args.warehouse and (args.drop_every or args.delay_ms != 5 or args.policy):
        p.error("Specify warehouse loss, delay_ms and policies in its JSON configuration")
    return args


def manifest(cfg, args):
    files = {}
    for folder in ("src", "modules"):
        for f in sorted((ROOT / folder).rglob("*")):
            if f.suffix in (".py", ".json", ".m"):
                files[f.relative_to(ROOT).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
    return dict(scenario=cfg, code=files, scene=SCENE_HASH, worker=worker_signature(), python=platform.python_version(),
                physics=args.physics, version=VERSIONS[args.physics], radio=args.radio,
                channel=args.channel, receiver=args.receiver, delay_ms=args.delay_ms, drop_every=args.drop_every)


def episode(cfg, plan, args, measure, write, keep=False):
    rid = "r" + uuid.uuid4().hex
    meta = manifest(cfg, args)
    mid = "m" + digest(meta)
    write(dict(kind="open", run_id=rid, manifest_id=mid, manifest=meta))
    alloc = Allocator(cfg["initial"]["allocate.grants"])
    radio = Radio(cfg, measure, args.delay_ms * 1_000_000, args.drop_every)
    score = Evaluation()
    history, granted, ranges = [], [], []
    delivered = 0

    def emit(record):
        nonlocal delivered
        reports = record["delivered"]["estimate.observations"]
        delivered += len(reports)
        ranges.extend(r["range_m"] for r in reports if r["status"] == "ok")
        if record["outputs"]["allocate.grants"]:
            granted.append(record["step_id"])
            record["exchange"] = radio.events[-1]
        if keep:
            history.append(record)
        write(dict(kind="step", **record))

    worker = cfg["nodes"]["world"]["executor"]
    remote = (args.remote, args.port) if args.remote else None
    with connection(args.physics, remote) as sock:
        world = Physics(sock, rid, worker, cfg, args.physics, mid)
        pending = run(cfg, plan, SCHEMAS,
                      dict(world=world, allocate=alloc, radio=radio, score=score), rid, emit)
    summary = dict(run_id=rid, policy=cfg["nodes"]["policy"]["config"]["policy"],
                   steps=len(score.positions), base_tick=world.base, grants=granted,
                   delivered=delivered, min_range_m=min(ranges, default=None),
                   max_range_m=max(ranges, default=None), lost=sum(e["status"] == "lost" for e in radio.events),
                   overruns=sum(e["status"] == "overrun" for e in radio.events),
                   airtime_ns=sum(e["airtime_ns"] for e in radio.events),
                   pending_reports=pending["estimate.observations"],
                   pending_requests=[r["request_id"] for r in alloc.pending],
                   expired=alloc.expired, retries=world.rpc.retries)
    write(dict(kind="close", **summary))
    print(json.dumps(summary), flush=True)
    return summary, history, score.positions


def execute(args, keep=False):
    cfg = json.loads(args.scenario.read_text(encoding="utf8"), object_pairs_hook=unique)
    if args.remote:
        cfg["executors"]["sim"].update(mode="remote", transport="mtls_tcp")
    sim = cfg["executors"]["sim"]
    check((sim["mode"], sim["transport"]) == (("remote", "mtls_tcp") if args.remote
          else ("local", "loopback_tcp")), "Executor settings do not match deployment")
    policies = ["fixed", "adaptive"] if args.compare else [args.policy or cfg["nodes"]["policy"]["config"]["policy"]]
    plans = []
    for policy in policies:
        variant = deepcopy(cfg)
        variant["nodes"]["policy"]["config"]["policy"] = policy
        plans.append((variant, compile_profile(variant)))
    runs = []
    with (args.trace.open("xb") if args.trace else nullcontext()) as trace:
        def write(row):
            if trace:
                trace.write(encode(row) + b"\n")
        with ranging(args.radio, args.channel, args.receiver) as measure:
            for scenario, plan in plans:
                runs.append(episode(scenario, plan, args, measure, write, keep))
    if args.compare:
        delta = max(abs(x-y) for a, b in zip(runs[0][2], runs[1][2], strict=True)
                    for p, q in zip(a, b, strict=True) for x, y in zip(p, q, strict=True))
        print(f"Maximum path difference: {delta:.9g} m", flush=True)
        check(delta <= .002, "Policy trajectories differ")
    return runs


def main():
    env = ROOT / ".venv"
    if sys.prefix == sys.base_prefix or Path(sys.prefix).resolve() != env.resolve():
        sys.exit("Use run.bat or ./run.sh to start Modular Twin in its project environment.")
    if sys.version_info[:2] != (3, 12) or sys.maxsize <= 2**32:
        sys.exit("Modular Twin requires 64-bit Python 3.12. Check your .venv.")
    print(f"Modular Twin | Python {platform.python_version()} (64-bit)")
    print(f"Interpreter: {sys.executable}")
    rt_commands = {"--rt-scan":"radio.rt_capture", "--rt-rebuild":"radio.rt_rebuild"}
    if len(sys.argv)>1 and sys.argv[1] in rt_commands:
        import subprocess
        rt = ROOT / ".venv-rt" / ("Scripts/python.exe" if sys.platform=="win32" else "bin/python")
        if not rt.is_file():
            sys.exit("Install the optional RT environment first. See docs/rt-capture.md.")
        import os
        result = subprocess.run([str(rt), "-P", "-s", "-B", "-m", rt_commands[sys.argv[1]], *sys.argv[2:]],
                                env=dict(os.environ, PYTHONPATH=str(ROOT / "src")))
        sys.exit(result.returncode)
    if sys.argv[1:2]==["--study"]:
        from evaluation.cli import main as study
        sys.exit(study(sys.argv[2:]))
    args = arguments()
    if args.viewer_run and args.warehouse:
        # The UI owns stdin for this child. Closing that pipe requests a clean stop.
        import os
        from threading import Event, Thread
        cancelled = Event()
        def watch_parent():
            try:
                os.read(0, 1)
            finally:
                cancelled.set()
        Thread(target=watch_parent, daemon=True).start()
        args.cancelled = cancelled.is_set
    try:
        if len(sys.argv) == 1 or args.viewer:
            from viewer.library import show
            show()
        elif args.site_hour:
            from environments.warehouse.site_export import export_site
            folder,results = export_site(args.site_hour,args.hour_output)
            print(json.dumps(results,indent=2))
            if args.desktop:
                from environments.warehouse.hour_export import load_hour
                from viewer.hour_view import show
                show(load_hour(folder),folder)
        elif args.a03_people:
            from environments.warehouse.hour_export import compare_people, load_hour
            print(json.dumps(compare_people(args.a03_people),indent=2))
            if args.desktop:
                from viewer.hour_view import show
                folder=args.a03_people/'COL'
                show(load_hour(folder),folder)
        elif args.replay_hour:
            from environments.warehouse.hour_export import load_hour
            from viewer.hour_view import show
            show(load_hour(args.replay_hour), args.replay_hour)
        elif args.a03_hour:
            from environments.warehouse.hour import HOUR, build_hour, summary
            scene = build_hour()
            print(json.dumps(dict(at_hour=summary(scene, HOUR), final=summary(scene, scene["duration_s"]),
                                  last_drop_s=max(e["dropped_s"] for e in scene["events"])), indent=2))
            if args.hour_output:
                from environments.warehouse.hour_export import export_hour
                export_hour(scene, args.hour_output)
                print(f"Saved {args.hour_output/'A03_hour.usda'}")
            if args.desktop:
                from viewer.hour_view import show
                show(scene, args.hour_output)
        elif args.render_run:
            from viewer.render import offline
            print(json.dumps(offline(args)))
        elif args.watch_run:
            from viewer.render import watch
            watch(args)
        elif args.replay:
            from viewer.studio import load_record
            from viewer.desktop import show
            if not args.first and args.count is None:
                from viewer.library import show as show_library, open_record
                show_library(lambda: open_record(args.replay), args.replay)
            elif args.replay.suffix.lower()==".mtr":
                show(load_record(args.replay), args.replay)
            else:
                from storage.journal import replay
                show(replay(args.replay,args.first,args.count or 2400), args.replay)
        elif args.fit_materials:
            from radio.calibration import fit
            from radio.device import configure as configure_device
            from controller.experiment import DEFAULT, settings
            cfg = settings(DEFAULT.with_name("dwm3001cdk.json"))
            cfg["device"]["channel"] = args.dwm_channel
            configure_device(cfg)
            print(json.dumps(fit(args.fit_materials,cfg),indent=2,allow_nan=False))
        elif args.compare_receivers or args.bern:
            from evaluation.benchmark import compare, bern
            from controller.experiment import DEFAULT, settings
            profile = settings(DEFAULT.with_name("dwm3001cdk.json"))["radio_profile"]
            with ranging("matlab","auto","adaptive") as measure:
                result = (bern(args.bern,measure,profile,args.dwm_channel) if args.bern else
                          compare(measure,profile,[31,53,79,101],args.dwm_channel))
                print(json.dumps(result,indent=2,allow_nan=False))
        elif args.export_physical:
            from storage.physical import export
            print(json.dumps(export(args.site,args.output),indent=2))
        elif args.verify_journal:
            from storage.journal import audit_journal
            print(json.dumps(audit_journal(args.verify_journal),indent=2))
        elif args.warehouse or args.audit_data or args.validate_links:
            from controller.experiment import launch
            if args.warehouse and not args.plan_only and not args.journal:
                outputs = ROOT / "outputs"
                outputs.mkdir(parents=True,exist_ok=True)
                args.journal = outputs / f"{args.warehouse.stem}-{uuid.uuid4().hex[:12]}.sqlite"
                print(f"Recording: {args.journal}", file=sys.stderr)
            print(json.dumps(launch(args), indent=2, allow_nan=False))
        elif args.list_modules:
            for module_id, spec in discover().items():
                info = spec.metadata
                print(f"{module_id}  {info['name']}  {info['version']}  [{info['status']}]")
        elif args.simulate or args.compare:
            execute(args)
    except (ValueError, OSError, RuntimeError, KeyError, ImportError, sqlite3.Error, EOFError) as error:
        sys.exit(f"Run failed: {error}")


if __name__ == "__main__":
    main()
