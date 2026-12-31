"""Crash-consistent warehouse run storage. One transaction per accepted interval."""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import sqlite3
import zlib

from common.protocol import check, encode, digest


class TraceHash:
    """Order-sensitive, resumable SHA-256 chain, one digest per interval."""
    def __init__(self):
        self.value = bytes(32)

    def update(self,data):
        self.value = hashlib.sha256(self.value+data).digest()

    def hexdigest(self):
        return self.value.hex()

    def restore(self,value):
        self.value = bytes.fromhex(value)
        check(len(self.value)==32,"Invalid checkpoint digest")


def pack(data):
    return zlib.compress(encode(data),1)


def unpack(blob):
    return json.loads(zlib.decompress(blob))


def snapshot(net):
    pairs = []
    for pair in net.pairs.values():
        states = {}
        for key,(adapter,_) in pair.pipeline.nodes.items():
            check(hasattr(adapter,"save_state") and hasattr(adapter,"load_state"),
                  f"Checkpoints require save_state/load_state for {key}")
            states[key] = adapter.save_state()
        pairs.append([pair.names,pair.observation,pair.inbox,states])
    return dict(pairs=pairs,book=net.book,stats=dict(net.stats),energy=dict(net.tags),
                grid=net.grid,last=net.last,wait=net.wait,elapsed=net.elapsed)


def restore(net, data):
    net.book = [(tuple(names),*values) for names,*values in data["book"]]
    net.stats.update(data["stats"])
    net.grid,net.last,net.elapsed = data["grid"],data["last"],data["elapsed"]
    net.wait = data["wait"]
    net.tags.clear()
    net.tags.update(data["energy"])
    for names,last,inbox,states in data["pairs"]:
        p = net.pairs[tuple(names)]
        p.observation, p.inbox = last,inbox
        for key,value in states.items():
            p.pipeline.nodes[key][0].load_state(value)


def frame_of(row):
    first = row["poses"][0]["tick"]
    return dict(k=row["step_id"],t=row["scene_s"],cargo=row["cargo"],results=row["results"],
                poses=[p for p in row["poses"] if p["tick"]==first])


class Journal:
    def __init__(self,path,resume,header):
        if not resume:
            path.touch(exist_ok=False)
        self.db = db = sqlite3.connect(path.resolve().as_uri()+"?mode=rw",uri=True,timeout=5)
        try:
            db.execute("PRAGMA synchronous=FULL")
            if not resume:
                db.execute("PRAGMA journal_mode=WAL")
                with db:
                    db.execute("CREATE TABLE run(header BLOB, checkpoint BLOB, summary BLOB)")
                    db.execute("INSERT INTO run(header) VALUES(?)",(pack(header),))
                    db.execute("CREATE TABLE steps(k INTEGER PRIMARY KEY,t REAL,payload BLOB,checksum TEXT)")
                    db.execute("CREATE TABLE links(k INTEGER,condition TEXT,pair TEXT,reading REAL,age_ns INTEGER,risk TEXT)")
                    db.execute("CREATE TABLE requests(condition TEXT,pair TEXT,id TEXT,"
                               "PRIMARY KEY(condition,pair,id)) WITHOUT ROWID")
                    db.execute("CREATE INDEX series ON links(condition,pair,k)")
            head,cp,end = db.execute("SELECT * FROM run").fetchone()
            self.header = unpack(head)
            check(end is None,"Run already completed")
            check(self.header["manifest_id"]==header["manifest_id"] and
                  digest(self.header["manifest"])==digest(header["manifest"]),"Resume manifest mismatch")
            self.state = None
            if cp:
                state,checksum = unpack(cp)
                check(digest(state)==checksum,"Damaged checkpoint")
                self.state = state
            self.start = self.state["next"] if cp else 0
            check(self.start==db.execute("SELECT coalesce(max(k)+1,0) FROM steps").fetchone()[0],"Checkpoint count")
        except BaseException:
            db.close()
            raise

    def close(self):
        self.db.close()

    def recover(self,networks,path_hash,trace_hash):
        for label,net in networks.items():
            snapshot(net)
            net.history = lambda pair,qid,label=label: self.db.execute(
                "SELECT 1 FROM requests WHERE condition=? AND pair=? AND id=?",
                (label,"/".join(pair),qid)).fetchone()
        if self.state is None:
            return
        for label,net in networks.items():
            restore(net,self.state["networks"][label])
        for k in range(max(0,self.start-32),self.start):
            at(self.db,k)
        path_hash.restore(self.state["path"])
        trace_hash.restore(self.state["decisions"])

    def commit(self,row,networks,path_hash,trace_hash):
        k = row["step_id"]
        cp = dict(next=k+1,path=path_hash.hexdigest(),decisions=trace_hash.hexdigest(),
                  networks={label:snapshot(n) for label,n in networks.items()})
        with self.db:
            self.db.execute("INSERT INTO steps VALUES(?,?,?,?)",(k,row["scene_s"],pack(row),digest(row)))
            self.db.executemany("INSERT INTO links VALUES(?,?,?,?,?,?)",
                ((k,label,"/".join(d["pair"]),d["range_m"],d["age_ns"],d["risk"])
                for label,data in row["results"].items() for d in data["decisions"]))
            self.db.executemany("INSERT INTO requests VALUES(?,?,?)",
                ((label,"/".join(d["pair"]),r["request_id"])
                 for label,data in row["results"].items() for d in data["decisions"] for r in d["requests"]))
            self.db.execute("UPDATE run SET checkpoint=?",(pack([cp,digest(cp)]),))

    def finish(self,summary):
        with self.db:
            self.db.execute("UPDATE run SET summary=?",(pack(summary),))


def read_db(path):
    return sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)


def at(db,k):
    row = db.execute("SELECT payload,checksum FROM steps WHERE k=?",(k,)).fetchone()
    check(row is not None,"No such committed step")
    step = unpack(row[0])
    check(step["step_id"]==k and digest(step)==row[1],"Invalid step")
    return frame_of(step)


def read_header(db):
    header,end = db.execute("SELECT header,summary FROM run").fetchone()
    return unpack(header),unpack(end) if end else None


def replay(path, first=0, count=2400):
    check(0<=first and 0<count<=2400,"Select 1..2400 replay windows")
    with closing(read_db(path)) as db:
        head,summary = read_header(db)
        check(summary is not None,"Run incomplete. Use --resume or --watch-run.")
        frames = [at(db,k) for k in range(first,min(first+count,summary["steps"]))]
        check(frames,"Empty selection")
        return dict(scene=head["scene"],frames=frames,config=head["manifest"]["config"],
                    options=head["options"],mode=head["mode"],summary=summary)


def audit_journal(path):
    """Explicit full scan, also usable on an interrupted run."""
    with closing(read_db(path)) as db:
        db.execute("BEGIN")
        blob, = db.execute("SELECT checkpoint FROM run").fetchone()
        check(blob is not None,"No checkpoint")
        cp,checksum = unpack(blob)
        check(digest(cp)==checksum,"Damaged checkpoint")
        path_hash,trace_hash = TraceHash(),TraceHash()
        head,summary = read_header(db)
        check(head["manifest_id"]=="m"+digest(head["manifest"]) and
              head["manifest"]["scene_hash"]==digest(head["scene"]),"Journal manifest mismatch")
        count = requests = links = 0
        series = iter(db.execute("SELECT k,condition,pair,reading,age_ns,risk FROM links ORDER BY k,rowid"))
        for k,blob,checksum in db.execute("SELECT k,payload,checksum FROM steps ORDER BY k"):
            row = unpack(blob)
            check(k==count==row["step_id"] and digest(row)==checksum,"Damaged step")
            path_hash.update(encode(row["poses"]))
            trace_hash.update(encode(row["results"]))
            expected = []
            for label,data in row["results"].items():
                for d in data["decisions"]:
                    expected.append((k,label,"/".join(d["pair"]),d["range_m"],d["age_ns"],d["risk"]))
                    for r in d["requests"]:
                        check(db.execute("SELECT 1 FROM requests WHERE condition=? AND pair=? AND id=?",
                              (label,"/".join(d["pair"]),r["request_id"])).fetchone(),"Missing request")
                        requests += 1
            actual = [next(series,None) for _ in expected]
            check(None not in actual and sorted(actual)==sorted(expected),"Journal link mismatch")
            links += len(expected)
            count += 1
        check(next(series,None) is None,"Unexpected journal link")
        if summary is not None:
            check(summary["steps"]==count==head["manifest"]["clock"]["windows"] and
                  summary["run_id"]==head["run_id"] and summary["manifest_id"]==head["manifest_id"] and
                  summary["path_sha256"]==cp["path"] and summary["decisions_sha256"]==cp["decisions"],
                  "Journal summary mismatch")
        check(db.execute("SELECT count(*) FROM requests").fetchone()[0]==requests,"Request count")
        check(count==cp["next"] and path_hash.hexdigest()==cp["path"] and
              trace_hash.hexdigest()==cp["decisions"],"Journal hash mismatch")
        return dict(steps=count,links=links,requests=requests,path_sha256=cp["path"],decisions_sha256=cp["decisions"])
