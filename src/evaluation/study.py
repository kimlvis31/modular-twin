"""Derived study results live in a separate SQLite database, never in a run journal."""
from contextlib import closing,contextmanager
from dataclasses import asdict
from hashlib import sha256,file_digest
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from time import perf_counter


def recording_hash(source):
    # Include uncheckpointed commits in the file identity. Empty WALs are transient.
    parts = []
    for path in (source,Path(str(source)+"-wal")):
        if path.is_file() and path.stat().st_size:
            with path.open("rb") as f:
                parts.append(file_digest(f,"sha256").hexdigest())
    return digest(parts)


from common.protocol import boundary,check,digest,encode
from environments.warehouse.sources import PROJECT
from environments.warehouse.usd_assets import hashes
from evaluation.episodes import Intervals,Rules
from evaluation.measures import Measures
from storage.journal import TraceHash,pack,read_db,read_header,unpack
from storage import events

SCHEMA = """
CREATE TABLE IF NOT EXISTS study_meta(version INTEGER PRIMARY KEY);
INSERT OR IGNORE INTO study_meta VALUES(1);
CREATE TABLE IF NOT EXISTS analyses(
 id TEXT PRIMARY KEY,source TEXT,run_id TEXT,condition TEXT,site TEXT,seed INTEGER,
 manifest TEXT,rules TEXT,summary TEXT,elapsed REAL,geometry TEXT,version TEXT);
CREATE TABLE IF NOT EXISTS geometry(id TEXT,k INTEGER,blob BLOB,checksum TEXT,PRIMARY KEY(id,k));
CREATE TABLE IF NOT EXISTS episodes(
 id TEXT,number INTEGER,pair TEXT,onset INTEGER,finish INTEGER,outcome TEXT,detail TEXT,
 PRIMARY KEY(id,number));
CREATE TABLE IF NOT EXISTS alarms(id TEXT,pair TEXT,onset INTEGER,finish INTEGER,matched INTEGER);
CREATE TABLE IF NOT EXISTS brakes(id TEXT,body TEXT,onset INTEGER,detail TEXT);
CREATE TABLE IF NOT EXISTS timeline(
 id TEXT,k INTEGER,kind TEXT,event TEXT,ns INTEGER,status TEXT,exchange_id TEXT,
 tx_id TEXT,parent TEXT,pair TEXT,detail TEXT);
CREATE INDEX IF NOT EXISTS by_pair ON timeline(id,pair,ns);
CREATE INDEX IF NOT EXISTS by_exchange ON timeline(id,exchange_id);
CREATE TABLE IF NOT EXISTS jobs(
 id TEXT PRIMARY KEY,spec TEXT,path TEXT,state TEXT,error TEXT,attempts INTEGER,analysis TEXT);
CREATE TABLE IF NOT EXISTS attempts(id TEXT,attempt INTEGER,state TEXT,error TEXT,elapsed REAL);
"""


def revision():
    files = [p for folder in ("src","modules","hardware","engines","scenarios")
             for p in sorted((PROJECT/folder).rglob("*")) if p.suffix in (".py",".m",".json",".html")]
    return digest([(p.relative_to(PROJECT).as_posix(),sha256(p.read_bytes()).hexdigest()) for p in files])


@contextmanager
def database(path):
    target = Path(path)
    check(target.suffix==".study","Choose a .study file distinct from the source journal")
    with closing(sqlite3.connect(target,timeout=2)) as db:
        names = {p for p, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        check(not names or ("study_meta" in names and db.execute(
            "SELECT version FROM study_meta").fetchall()==[(1,)]),"Unknown study schema")
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        with db:
            yield db


def completed(src,condition=None):
    h,end = read_header(src)
    m = h["manifest"]
    check(end and m["config"].get("schedule_id") in ("a2_base","a3_base","a5_base")
          and h["manifest_id"]=="m"+digest(m)==end["manifest_id"]
          and digest(h["scene"])==m["scene_hash"] and h["run_id"]==end["run_id"]
          and end["steps"]==m["clock"]["windows"]==src.execute("SELECT COUNT(*) FROM steps").fetchone()[0],
          "Expected a complete site recording with matching metadata")
    options = end["runs"]
    label = condition or (next(iter(options)) if len(options)==1 else None)
    check(label in options,"Select a condition from "+", ".join(options))
    return h,end,label


def interrupted(cancel):
    if cancel and cancel():
        raise InterruptedError("Study cancelled")


def geometry(db,source,h,end,radius,version,cancel,progress):
    m = h["manifest"]
    s = h["scene"]
    cfg = m["config"]
    check(s.get("usd_assets")==hashes(s["schedule"]["site"]),"USD assets changed since the recording")
    key = digest([version,s["schedule_hash"],s["usd_assets"],end["path_sha256"],
                  cfg["start_s"],end["steps"],cfg["rate_hz"],bool(cfg.get("interactive")),radius])
    if db.execute("SELECT count(*) FROM geometry WHERE id=?",(key,)).fetchone()[0]==end["steps"]:
        return key
    python = PROJECT/".venv-rt"/("Scripts/python.exe" if os.name=="nt" else "bin/python")
    check(python.is_file(),"Pair clearance requires the controller RT environment")
    cmd = [str(python),"-B","-s","-P","-m","evaluation.clearance",str(source),str(radius),h["manifest_id"]]
    env = dict(os.environ,PYTHONPATH=str(PROJECT/"src"))
    with subprocess.Popen(cmd,env=env,stdout=subprocess.PIPE,stdin=subprocess.DEVNULL,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as process:
        try:
            count = 0
            for line in process.stdout:
                interrupted(cancel)
                k,values = json.loads(line)
                check(k==count,"Missing geometry interval")
                db.execute("INSERT INTO geometry VALUES(?,?,?,?)",(key,k,pack(values),digest(values)))
                count += 1
                if progress and count%10==0:
                    progress("Geometry",count,end["steps"])
            check(process.wait()==0 and count==end["steps"],"Clearance reconstruction failed")
        finally:
            if process.poll() is None:
                process.kill()
    return key


def analyze(source,target,rules,condition=None,cancel=None,progress=None):
    source = Path(source).resolve(strict=True)
    check(Path(target).resolve()!=source,"Use a separate study database")
    start = perf_counter()
    version = digest({p:sha256((PROJECT/"src"/p).read_bytes()).hexdigest() for p in (
        "evaluation/study.py","evaluation/measures.py","evaluation/episodes.py","evaluation/physical.py",
        "evaluation/clearance.py","radio/clearance.py","radio/rt_scene.py","controller/interactive.py",
        "environments/warehouse/usd_assets.py","environments/warehouse/hour.py",
        "environments/warehouse/geometry.py","common/contracts.py","storage/events.py")})
    with closing(read_db(source)) as src,database(target) as db:
        src.execute("BEGIN")
        h,end,label = completed(src,condition)
        m = h["manifest"]
        cfg,scene = m["config"],h["scene"]
        fingerprint = recording_hash(source)
        identity = digest([version,str(source),fingerprint,end["manifest_id"],end["run_id"],label,end["path_sha256"],
                           end["decisions_sha256"],asdict(rules)])
        prior = db.execute("SELECT summary FROM analyses WHERE id=?",(identity,)).fetchone()
        if prior:
            return identity,json.loads(prior[0])
        interrupted(cancel)
        key = geometry(db,source,h,end,rules.exit_m,version,cancel,progress)
        truth = Intervals(rules)
        metrics = Measures(scene,label)
        path,results = TraceHash(),TraceHash()
        source_rows = src.execute("SELECT k,payload,checksum FROM steps ORDER BY k")
        samples = db.execute("SELECT k,blob,checksum FROM geometry WHERE id=? ORDER BY k",(key,))
        for i,((k,raw,checksum),(idx,geometry_blob,signature)) in enumerate(zip(source_rows,samples,strict=True)):
            interrupted(cancel)
            row = unpack(raw)
            hz = cfg["rate_hz"]
            check(k==idx==i==row["step_id"] and row["run_id"]==end["run_id"]
                  and row["t0_ns"]==boundary(k,hz) and row["t1_ns"]==boundary(k+1,hz)
                  and digest(row)==checksum,"Damaged recording interval")
            path.update(encode(row["poses"]))
            results.update(encode(row["results"]))
            events.verify(src,row)
            values = unpack(geometry_blob)
            check(digest(values)==signature and values[0][0]==row["t0_ns"]
                  and values[-1][0]<row["t1_ns"],"Corrupt clearance samples")
            for t,hits in values:
                truth.sample(t,hits)
            records = []
            metrics.step(row,records.append)
            db.executemany("INSERT INTO timeline VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                           ((identity,*r) for r in records))
            if progress and (i+1)%10==0:
                progress("Evidence",i+1,end["steps"])
        check(path.hexdigest()==end["path_sha256"] and results.hexdigest()==end["decisions_sha256"],
              "Source trace mismatch")
        summary,episodes,alarms = metrics.summary(truth.finish(metrics.end),rules,end)
        check(recording_hash(source)==fingerprint,"Recording changed during analysis")
        summary.update(max_sample_stride_ns=truth.max_stride,source_bytes=source.stat().st_size,
                       recording_hash=fingerprint,schedule_hash=scene["schedule_hash"],
                       treatment=cfg.get("interactive",{}).get("policy"),
                       origin_s=cfg["start_s"],replayed=m["execution"]["input"]=="sensors",
                       path_hash=path.hexdigest(),result_hash=results.hexdigest(),
                       source_kind=m["execution"]["input"],mode=m["execution"]["mode"])
        db.executemany("INSERT INTO episodes VALUES(?,?,?,?,?,?,?)",
            ((identity,i,e["pair"],e["start_ns"],e["end_ns"],e["outcome"],json.dumps(e))
             for i,e in enumerate(episodes,1)))
        db.executemany("INSERT INTO alarms VALUES(?,?,?,?,?)",
            ((identity,a["pair"],a["start_ns"],a["end_ns"],int(a["matched"])) for a in alarms))
        db.executemany("INSERT INTO brakes VALUES(?,?,?,?)",
            ((identity,b["body"],b["issued_ns"],json.dumps(b)) for b in metrics.brake_history))
        interrupted(cancel)
        db.execute("INSERT INTO analyses VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (identity,str(source),end["run_id"],label,cfg["schedule_id"],int(label.split("/")[0]),
             encode(m).decode(),encode(asdict(rules)).decode(),encode(summary).decode(),perf_counter()-start,key,version))
        return identity,summary
