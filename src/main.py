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
    action.add_argument("--warehouse", type=Path, nargs="?", const=ROOT/"scenarios/warehouse/a03.json")
    action.add_argument("--replay", type=Path, help="Open a saved .mtr in the desktop viewer")
    action.add_argument("--render-run",type=Path,help="Render committed SQLite frames to --record")
    action.add_argument("--watch-run",type=Path,help="Watch the latest committed SQLite frame via Isaac")
    p.add_argument("--first",type=int,default=0,help="First step in SQLite replay")
    p.add_argument("--count",type=int,help="Window count (replay and .mtr default to 2400, MP4 defaults to all)")
    p.add_argument("--mp4",type=Path,help="Encode selected windows from --render-run")
    p.add_argument("--parquet",type=Path,help="Export all per-link metrics from --render-run")
    p.add_argument("--journal",type=Path,help="Store committed windows and recoverable state in SQLite")
    p.add_argument("--resume",action="store_true")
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
    p.add_argument("--plan-only", action="store_true")
    p.add_argument("--dashboard", type=Path)
    p.add_argument("--desktop", action="store_true", help="Open the native viewer after the warehouse run")
    p.add_argument("--record", type=Path, help="Save a .mtr for offline desktop replay")
    p.add_argument("--camera", action="store_true", help="Capture Isaac Sim frames for replay")
    p.add_argument("--view", action="store_true", help="Render warehouse playback in Isaac Sim")
    p.add_argument("--scenario", type=Path, default=ROOT / "docs/uwb.scenario.json")
    p.add_argument("--physics", choices=VERSIONS, default="linear")
    p.add_argument("--radio", choices=["geometry", "matlab"], default="geometry")
    p.add_argument("--channel", choices=["ideal", "los", "nlos", "auto"], default="ideal")
    p.add_argument("--receiver", choices=["peak", "early", "adaptive"], default="peak")
    p.add_argument("--policy", choices=["adaptive", "fixed"])
    p.add_argument("--delay-ms", type=int, default=5)
    p.add_argument("--drop-every", type=int, default=0)
    p.add_argument("--remote", metavar="HOST")
    p.add_argument("--port", type=int, default=5607)
    p.add_argument("--trace", type=Path, help="create a new evaluation-only JSONL file")
    args = p.parse_args(argv)
    if (args.assign or args.sensing) and not args.warehouse:
        p.error("--assign and --sensing require --warehouse")
    if args.compare_receivers or args.bern or args.fit_materials:
        args.dwm_channel = args.dwm_channel or 5
    elif args.dwm_channel and not args.warehouse:
        p.error("Select a DWM3001CDK experiment with --dwm-channel")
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
                or args.physics != "linear" or args.radio != "geometry" or args.policy or args.remote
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
            if args.replay.suffix.lower()==".mtr":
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
        elif args.verify_journal:
            from storage.journal import audit_journal
            print(json.dumps(audit_journal(args.verify_journal),indent=2))
        elif args.warehouse or args.audit_data or args.validate_links:
            from controller.experiment import launch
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
