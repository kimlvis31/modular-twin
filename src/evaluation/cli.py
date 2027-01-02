"""Study command line. The desktop also uses this entry point in a separate process."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
from threading import Event,Thread

from evaluation import experiments,report
from evaluation.study import Rules,analyze,read_db


def main(argv):
    parser = argparse.ArgumentParser(prog="run --study")
    parser.add_argument("--parent",action="store_true")
    sub = parser.add_subparsers(dest="action",required=True)
    for name in ("plan","run","evaluate","summary","export","event","compare"):
        p = sub.add_parser(name)
        if name in ("plan","run"):
            p.add_argument("plan",type=Path)
            p.add_argument("--worker-target")
        if name=="evaluate":
            p.add_argument("recording",type=Path)
            p.add_argument("--condition")
            for k in ("enter-m","exit-m","minimum-ms","lead-ms"):
                p.add_argument("--"+k,type=float if k.endswith("-m") else int,required=k.endswith("-m"),default=0)
        p.add_argument("study",type=Path)
        if name=="export":
            p.add_argument("folder",type=Path)
        if name=="event":
            p.add_argument("id")
            p.add_argument("number",type=int)
        if name=="compare":
            p.add_argument("reference")
            p.add_argument("candidate")
        if name in ("summary","compare","export"):
            p.add_argument("--independent-seeds",action="store_true")
    a = parser.parse_args(argv)
    stop = Event()
    if a.parent:
        def monitor():
            try:
                os.read(0,1)
            finally:
                stop.set()
        Thread(target=monitor,daemon=True).start()

    def progress(key,n,total):
        print(f"{key}  {n}/{total}",flush=True)

    result = 0
    try:
        if a.action in ("plan","run"):
            rules,jobs = experiments.prepare(a.plan,a.study,a.worker_target)
            if a.action=="plan":
                data = experiments.preview(jobs)
                result = int(bool(data["missing"]))
            else:
                data = experiments.run(a.study,rules,jobs,stop.is_set,progress)
                result = int(any(r["error"] for r in data))
        elif a.action=="evaluate":
            data = analyze(a.recording,a.study,Rules(a.enter_m,a.exit_m,a.minimum_ms*10**6,a.lead_ms*10**6),
                           a.condition,stop.is_set,progress)
        elif a.action=="export":
            data = report.export(a.study,a.folder,a.independent_seeds,stop.is_set)
        else:
            with closing(read_db(a.study)) as db:
                if a.action=="event":
                    data = report.event(db,a.id,a.number)
                else:
                    rows = list(report.runs(db))
                    if a.action=="summary":
                        data = dict(runs=rows,statistics=list(report.groups(rows,a.independent_seeds)))
                    else:
                        data = report.compare(rows,a.reference,a.candidate,a.independent_seeds)
        print(json.dumps(data,indent=2,allow_nan=False))
        return result
    except Exception as exc:
        print(f"Study failed. {type(exc).__name__} {exc}",flush=True)
        return 1
