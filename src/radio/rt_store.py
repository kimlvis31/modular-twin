"""Versioned SQLite channel snapshots and lossless little-endian complex64 arrays."""
import hashlib
import json
import sqlite3
import zlib
from contextlib import closing


SCHEMA = """
CREATE TABLE rt_run(id INTEGER PRIMARY KEY CHECK(id=1), manifest TEXT NOT NULL,
    planned INTEGER NOT NULL, link_count INTEGER NOT NULL, complete INTEGER NOT NULL DEFAULT 0);
CREATE TABLE frame(t_ns INTEGER PRIMARY KEY, pose_json TEXT NOT NULL, pose_sha256 TEXT NOT NULL,
    update_s REAL, trace_s REAL, extract_s REAL, matlab_s REAL, write_s REAL);
CREATE TABLE rt_snapshot(id INTEGER PRIMARY KEY,t_ns INTEGER NOT NULL REFERENCES frame,
    tx TEXT NOT NULL,rx TEXT NOT NULL,frequency_hz INTEGER NOT NULL,status TEXT NOT NULL,
    UNIQUE(t_ns,tx,rx,frequency_hz));
CREATE INDEX by_module ON rt_snapshot(rx,tx,t_ns);
CREATE TABLE rt_path(snapshot INTEGER REFERENCES rt_snapshot, ordinal INTEGER, tau_s REAL,
    gain_re REAL,gain_im REAL,interactions TEXT,theta_tx REAL,phi_tx REAL,theta_rx REAL,phi_rx REAL,
    doppler_hz REAL,PRIMARY KEY(snapshot,ordinal)) WITHOUT ROWID;
CREATE TABLE waveform(snapshot INTEGER,kind TEXT,fs_hz REAL,count INTEGER,sha256 TEXT,
    samples BLOB,PRIMARY KEY(snapshot,kind)) WITHOUT ROWID;
"""


def encode(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def connect(path,manifest,times,links,resume):
    new = not path.exists()
    if new == resume:
        raise ValueError("Use a fresh file, or --resume with an existing RT journal")
    if new:
        path.parent.mkdir(parents=True,exist_ok=True)
        path.touch(exist_ok=False)
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        if new:
            with db:
                db.executescript(SCHEMA)
                db.execute("INSERT INTO rt_run VALUES(1,?,?,?,0)",(encode(manifest),len(times),links))
        row = db.execute("SELECT manifest,planned,link_count FROM rt_run").fetchone()
        if row != (encode(manifest),len(times),links):
            raise ValueError("Different recording inputs or engine configuration")
        done = db.execute("SELECT t_ns,count(*) FROM rt_snapshot GROUP BY t_ns ORDER BY t_ns").fetchall()
        if done != [(t,links) for t in times[:len(done)]] or len(done)!=db.execute(
                "SELECT count(*) FROM frame").fetchone()[0]:
            raise ValueError("Non-contiguous or incomplete journal")
        return db,len(done)
    except BaseException:
        db.close()
        raise


def put_array(db,snapshot,kind,fs,arr):
    data = arr.astype("<c8",copy=False).tobytes()
    stamp = digest(data)
    if snapshot==0:
        first = db.execute("SELECT sha256 FROM waveform WHERE snapshot=0").fetchone()
        if first:
            if first[0]!=stamp:
                raise ValueError("TX changed inside one reference run")
            return
    db.execute("INSERT INTO waveform VALUES(?,?,?,?,?,?)",
               (snapshot,kind,fs,len(arr),stamp,zlib.compress(data,1)))


def read_array(db,snapshot,kind):
    import numpy as np
    fs,n,stamp,compressed = db.execute("SELECT fs_hz,count,sha256,samples FROM waveform "
        "WHERE snapshot=? AND kind=?",(snapshot,kind)).fetchone()
    data = zlib.decompress(compressed)
    if len(data)!=8*n or digest(data)!=stamp:
        raise ValueError("Corrupt waveform")
    return fs,np.frombuffer(data,dtype="<c8")


def read_paths(db,key):
    return db.execute("SELECT tau_s,gain_re,gain_im FROM rt_path WHERE snapshot=? "
                      "ORDER BY ordinal",(key,)).fetchall()


def store(db,t,positions,pairs,frequency,outputs,timings):
    import time
    start = time.perf_counter()
    with db:
        pose = encode(positions)
        db.execute("INSERT INTO frame VALUES(?,?,?,?,?,?,?,0)",
                   (t,pose,digest(pose.encode()),*timings))
        keys = []
        for (tx,rx),rows in pairs.items():
            key = db.execute("INSERT INTO rt_snapshot(t_ns,tx,rx,frequency_hz,status) "
                "VALUES(?,?,?,?,?)",(t,tx,rx,frequency,"ok" if rows else "no_path")).lastrowid
            keys.append(key)
            db.executemany("INSERT INTO rt_path VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ((key,i,d,x,y,encode(steps),*angles) for i,(d,x,y,steps,*angles) in enumerate(rows)))
        offset = 0
        generator_time = 0.
        last = time.perf_counter()
        for signal,tx,fs,cir in outputs:
            generator_time += time.perf_counter()-last
            put_array(db,0,"tx",fs,tx)
            for j in range(signal.shape[1]):
                key = keys[offset+j]
                put_array(db,key,"cir",fs,cir[:,j])
                put_array(db,key,"rx",fs,signal[:,j])
            offset += signal.shape[1]
            last = time.perf_counter()
        if outputs and offset!=len(keys):
            raise ValueError("Incomplete waveform block")
        db.execute("UPDATE frame SET write_s=?,matlab_s=matlab_s+? WHERE t_ns=?",
                   (time.perf_counter()-start-generator_time,generator_time,t))


def verify(path):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone()!=("ok",) or db.execute(
                "PRAGMA foreign_key_check").fetchone():
            raise ValueError("Invalid journal")
        manifest,frames,links,complete = db.execute(
            "SELECT manifest,planned,link_count,complete FROM rt_run").fetchone()
        n,missing = db.execute("SELECT count(*),sum(status='no_path') FROM rt_snapshot").fetchone()
        if not complete or n!=frames*links:
            raise ValueError("Partial capture")
        if db.execute("SELECT count(*) FROM rt_snapshot s WHERE (status='ok') != "
                      "EXISTS(SELECT 1 FROM rt_path p WHERE p.snapshot=s.id)").fetchone()[0]:
            raise ValueError("Path status mismatch")
        expected = 0 if json.loads(manifest)["paths_only"] else 2*n+1
        arrays = db.execute("SELECT count(*) FROM waveform").fetchone()[0]
        if arrays!=expected:
            raise ValueError("Waveform count mismatch")
        for key,kind in db.execute("SELECT snapshot,kind FROM waveform"):
            read_array(db,key,kind)
        return dict(frames=frames,links=n,empty=missing,arrays=arrays,
                    paths=db.execute("SELECT count(*) FROM rt_path").fetchone()[0],bytes=path.stat().st_size)
