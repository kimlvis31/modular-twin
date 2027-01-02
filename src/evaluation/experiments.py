"""Declarative experiments. Only the existing controller can execute a simulation."""
from contextlib import closing,contextmanager
from hashlib import file_digest
from itertools import product
import json
import os
from importlib.util import find_spec
import re
from math import prod
from pathlib import Path
import shutil
import sys
from time import perf_counter

from common.protocol import check,digest,encode,unique
from controller.experiment import launch
from core.domains import program
from environments.warehouse.base import SITES
from environments.warehouse.people import schedule_path
from environments.warehouse.usd_assets import hashes
from evaluation.study import PROJECT,Rules,analyze,database,interrupted,revision,recording_hash
from radio.rt_options import SWITCHES,NUMBERS,flag
from storage.journal import read_db,read_header

VALUES = set("""sensing firmware anchor_firmware tag_firmware baud dwm_channel frequency_model
    subbands fidelity cargo_material rt_workers matlab_engines matlab_batch_size receiver""".split())
TOGGLES = set("pipeline async_storage serial uwb_gpu uwb_gpu_batch".split())
LIVE = {"actuation","brake_ticks","concurrent_radio"}
COMMON = {"mode","seed","start_s","seconds","system","rt"} | VALUES | TOGGLES


def sha(p):
    with Path(p).open("rb") as f:
        return file_digest(f,"sha256").hexdigest()


def expand(plan):
    check(isinstance(plan,dict) and plan.keys()<= {"rules","base","sweep"},"Invalid study plan")
    rules = Rules(**plan["rules"])
    base,sweep = plan["base"],plan.get("sweep",{})
    check(isinstance(base,dict) and isinstance(sweep,dict)
          and all(isinstance(a,list) and a for a in sweep.values())
          and prod(map(len,sweep.values()))<=512,"Expected 1..512 combinations")
    choices = [base | dict(zip(sweep,values)) for values in product(*sweep.values())]
    check(len({digest(c) for c in choices})==len(choices),"Duplicate combinations")
    return rules,choices


def arguments_for(spec,output,worker=None):
    from main import arguments
    mode = spec["mode"]
    check(mode in ("batch","physical","interactive","sensors"),"Invalid study mode")
    live = mode=="interactive"
    if worker:
        check(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,252}",worker),"Invalid worker alias")
    if mode=="sensors":
        allowed = {"mode","input","condition","server"}
    elif mode=="physical":
        allowed = COMMON | {"input"}
    else:
        allowed = COMMON | {"site"} | (LIVE if live else set())
    check(not spec.keys()-allowed,f"Unsupported {mode} fields {sorted(spec.keys()-allowed)}")
    if "input" in allowed:
        args = ["--batch",mode,"--input",str(Path(spec["input"]).resolve(strict=True)),"--output",str(output)]
    else:
        check(spec["site"] in SITES,"Invalid base site")
        args = ["--warehouse",str(PROJECT/"scenarios/warehouse/a03_people.json"),
                "--schedule",spec["site"],"--journal",str(output)]
    if live:
        args += ["--interactive","--physics","isaac"]
        if worker:
            args += ["--worker-target",worker,"--reconnect","1"]
    if mode!="sensors":
        check(type(spec["seconds"]) is int and 0<spec["seconds"]<=86400 and
              type(spec["seed"]) is int and 0<=spec["seed"]<2**31,"Invalid interval or seed")
        if "system" in spec:
            check(type(spec["system"]) is dict,"Expected inline system settings")
            args += ["--system",json.dumps(spec["system"])]
        rt = spec.get("rt",{})
        check(type(rt) is dict and rt.keys()<=(SWITCHES|NUMBERS).keys(),"Invalid RT parameters")
        for k,v in rt.items():
            if k in SWITCHES:
                check(type(v) is bool,"Expected a boolean RT switch")
                args.append(flag(k,enabled=v))
            else:
                check(type(v) is int,"Expected an integer RT parameter")
                args.extend([flag(k),str(v)])
        if spec.get("sensing")=="adaptive" and not live and not spec.get("serial") and not (
                spec.get("uwb_gpu") or spec.get("uwb_gpu_batch")):
            args += ["--window-parallel"]
    elif "server" in spec:
        program("server",spec["server"])
    for k in sorted(spec.keys()-{"mode","seed","site","input","system","rt","server"}):
        value = spec[k]
        if k in TOGGLES or k=="concurrent_radio":
            check(type(value) is bool,"Expected boolean "+k)
            if value:
                args.append(flag(k,""))
        else:
            check(type(value) in (str,int) and not str(value).startswith("-"),"Invalid "+k)
            args.extend([flag(k,""),str(value)])
    try:
        parsed = arguments(args+["--audit-run"])
    except SystemExit as exc:
        raise ValueError("Invalid controller arguments") from exc
    check(parsed.sensing!="both" and ("sensing" not in spec or spec["sensing"]==parsed.sensing),
          "Select one policy consistent with the grant interval")
    parsed.experiment_seed = spec.get("seed")
    parsed.server_program = spec.get("server")
    return parsed


def inputs(spec):
    if "input" in spec:
        return recording_hash(Path(spec["input"]))
    return digest([sha(schedule_path(spec["site"])/"schedule.json"),hashes(SITES[spec["site"]])])


def prepare(file,target,worker=None):
    file = Path(file).resolve(strict=True)
    target = Path(target).resolve()
    check(target.suffix==".study","Expected a .study file")
    rules,choices = expand(json.loads(file.read_text(encoding="utf-8-sig"),object_pairs_hook=unique))
    code = revision()
    runtime = dict(python=sys.version,platform=sys.platform,rt_requirements=sha(PROJECT/"setup/requirements-rt.txt"),
                   engines=os.environ.get("MT_MATLAB_ENGINES","1"))
    folder = target.with_suffix(".runs")
    jobs = []
    for spec in choices:
        if "input" in spec:
            spec["input"] = str((file.parent/spec["input"]).resolve(strict=True))
        args = arguments_for(spec,folder/"preview.sqlite",worker)
        config = dict(spec=spec,code=code,source=inputs(spec),runtime=runtime,
                      worker=worker if args.interactive else None)
        key = digest(config)
        path = folder/(key+".sqlite")
        args.journal = path
        if args.batch:
            args.output = path
        jobs.append((key,config,path,args))
    check(len({key for key,*_ in jobs})==len(jobs),"Duplicate normalized conditions")
    return rules,jobs


def preview(jobs):
    rt = PROJECT/".venv-rt"/("Scripts/python.exe" if sys.platform=="win32" else "bin/python")
    needs = ["OpenUSD and FCL"]
    missing = []
    if not rt.is_file():
        missing.append(".venv-rt")
    else:
        import subprocess
        probe = "import importlib.util as u,sys;print(*[m for m in sys.argv[1:] if u.find_spec(m) is None])"
        modules = ["pxr","fcl","numpy"]
        if any(args.batch!="sensors" for *_,args in jobs):
            modules.extend(["sionna","drjit","mitsuba"])
        missing += subprocess.check_output([str(rt),"-I","-B","-c",probe,*modules],
            text=True,timeout=20,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)).split()
    if any(args.batch!="sensors" for *_,args in jobs):
        needs += ["Sionna RT CUDA","MATLAB"]
        root = Path(os.getenv("MATLAB_ROOT",r"C:\Program Files\MATLAB\R2026b"))
        if not (root/"extern/engines/python/dist").is_dir() and not find_spec("matlab"):
            missing.append("MATLAB Engine for Python")
    if any(args.interactive for *_,args in jobs):
        needs.append("Isaac Sim with registered target or local runtime")
        root = Path(os.getenv("ISAAC_ROOT",r"C:\isaacsim"))
        if any(args.interactive and not args.worker_target for *_,args in jobs):
            if not (root/("python.bat" if os.name=="nt" else "python.sh")).is_file():
                missing.append("Local Isaac Sim")
        if any(args.worker_target for *_,args in jobs):
            certs = Path(os.getenv("MT_CERT_DIR",PROJECT/"certs"))
            missing.extend(n for n in ("controller.pem","controller.key","ca.pem") if not (certs/n).is_file())
            if not shutil.which("ssh"):
                missing.append("SSH")
    items = []
    duration = 0
    engines = []
    workers = []
    for key,config,path,args in jobs:
        if not path.exists():
            state = "new"
        else:
            with closing(read_db(path)) as db:
                state = "verify completed" if read_header(db)[1] else "resume"
        # Use the controller's ordinary validation without starting any engines.
        args.plan_only = True
        try:
            plan = launch(args)
        finally:
            args.plan_only = False
        if args.batch=="sensors":
            with closing(read_db(args.input)) as db:
                manifest = read_header(db)[0]["manifest"]
                duration += manifest["config"]["seconds"]
        else:
            duration += args.seconds
        workers.append(0 if args.batch=="sensors" else args.rt_workers)
        engines.append(0 if args.batch=="sensors" else args.matlab_engines or
                       (1 if args.time_parallel or args.concurrent_radio else int(config["runtime"]["engines"])))
        items.append(dict(id=key,state=state,preview_hash=plan["hash"],**config))
    return dict(count=len(jobs),conditions=items,requirements=needs,missing=missing,
                available_mib=shutil.disk_usage(jobs[0][2].parent.parent).free//2**20,
                peak_rt_workers=max(workers),max_configured_matlab=max(engines),
                scheduled_s=duration)


@contextmanager
def owner(target):
    # An OS lock is released on process death, unlike a persisted "running" flag.
    path = Path(target).with_suffix(".runs")
    path.mkdir(exist_ok=True)
    with (path/"queue.lock").open("a+b") as lock:
        lock.seek(0)
        if sys.platform=="win32":
            import msvcrt
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield


def usage(path):
    peak = {}
    wall = None
    if path and path.is_file():
        with path.open(encoding="utf8") as log:
            for line in log:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                wall = r.get("elapsed_s",wall)
                for k in ("controller_rss","peak_bytes","gpu_used_mib"):
                    v = r.get(k)
                    if isinstance(v,list):
                        v = sum(v)
                    if v is not None:
                        peak[k] = max(v,peak.get(k,0))
    return dict(simulator_wall_s=wall,**peak)


def run(target,rules,jobs,cancel=None,progress=None):
    result = []
    with owner(target):
        with database(target) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS costs(id TEXT,attempt INTEGER,simulator_wall_s REAL,
                          controller_rss INTEGER,peak_bytes INTEGER,gpu_used_mib INTEGER)""")
            for key,config,path,args in jobs:
                if path.exists():
                    check(db.execute("SELECT 1 FROM jobs WHERE id=? AND attempts>0",(key,)).fetchone(),
                          "Unowned existing recording")
                db.execute("INSERT OR IGNORE INTO jobs VALUES(?,?,?,'queued',NULL,0,NULL)",
                           (key,encode(config).decode(),str(path)))
        for i,(key,config,path,args) in enumerate(jobs,1):
            interrupted(cancel)
            if progress:
                progress(key,i,len(jobs))
            start = perf_counter()
            with database(target) as db:
                attempt,record,previous = db.execute("SELECT attempts,path,analysis FROM jobs WHERE id=?",
                                                     (key,)).fetchone()
                check(record==str(path),"Study output directory changed")
                attempt += 1
                db.execute("UPDATE jobs SET state='running',error=NULL,attempts=? WHERE id=?",(attempt,key))
            analysis,error,state = previous,None,"failed"
            log = None
            try:
                check(inputs(config["spec"])==config["source"] and revision()==config["code"],
                      "Inputs changed since planning")
                finished = False
                if previous:
                    with closing(read_db(target)) as db:
                        old = db.execute("SELECT summary FROM analyses WHERE id=?",(previous,)).fetchone()
                    check(old and recording_hash(path)==json.loads(old[0])["recording_hash"],
                          "Previously evaluated recording has changed or is missing")
                if path.exists():
                    check(attempt>1,"Unowned existing run")
                    with closing(read_db(path)) as db:
                        finished = read_header(db)[1] is not None
                    args.resume = not finished
                if not finished:
                    args.resume = path.exists()
                    args.cancelled = cancel
                    args.run_log = log = path.with_suffix(f".{attempt}.jsonl")
                    launch(args)
                interrupted(cancel)
                analysis,_ = analyze(path,target,rules,cancel=cancel,progress=progress)
                state = "reused" if finished else "done"
            except Exception as exc:
                state = "cancelled" if isinstance(exc,InterruptedError) or (cancel and cancel()) else "failed"
                error = f"{type(exc).__name__} {exc}"
            finally:
                with database(target) as db:
                    if log:
                        info = usage(log)
                        db.execute("INSERT INTO costs VALUES(?,?,?,?,?,?)",
                                   (key,attempt,*(info.get(k) for k in
                                    ("simulator_wall_s","controller_rss","peak_bytes","gpu_used_mib"))))
                    db.execute("UPDATE jobs SET state=?,error=?,analysis=? WHERE id=?",(state,error,analysis,key))
                    db.execute("INSERT INTO attempts VALUES(?,?,?,?,?)",
                               (key,attempt,state,error,perf_counter()-start))
            result.append(dict(id=key,state=state,error=error,analysis=analysis))
            if state=="cancelled":
                break
    return result
