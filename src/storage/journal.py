"""Crash-consistent warehouse run storage. One transaction per accepted interval."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from collections import Counter
from time import perf_counter
from pathlib import Path
import hashlib
import json
import sqlite3
import zlib

from common.protocol import boundary, check, encode, digest
from storage.readings import ServerInputs
from storage import events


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


def truck_samples(row):
    """Store each executed tick once, including the initial pose."""
    k = row["step_id"]
    return [[r["tick"],r["body_id"],*r["p_m"][:2],r["q_wxyz"][0],r["q_wxyz"][3],
             r["lift_m"],r["route_s"]] for r in row["poses"]
            if "route_s" in r and (not k or r["tick"]!=row["poses"][0]["tick"])]


def snapshot(net):
    pairs = []
    for pair in net.pairs.values():
        states = {}
        for key,(adapter,_) in pair.pipeline.nodes.items():
            check(hasattr(adapter,"save_state") and hasattr(adapter,"load_state"),
                  f"Checkpoints require save_state/load_state for {key}")
            states[key] = adapter.save_state()
        pairs.append([pair.names,pair.observation,pair.inbox,states])
    return dict(frames=getattr(net,"frames",[]),deployment=net.save_devices() if hasattr(net,"save_devices") else None,pairs=pairs,book=net.book,stats=dict(net.stats),energy=dict(net.tags),
                grid=net.grid,last=net.last,wait=net.wait,elapsed=net.elapsed)


def restore(net, data):
    net.frames = data.get("frames",[])
    net.book = [(tuple(names),*values) for names,*values in data["book"]]
    if data.get("deployment") is not None:
        net.restore_devices(data["deployment"])
    net.stats.clear()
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
    frame = dict(k=row["step_id"],t=row["scene_s"],cargo=row["cargo"],results=row["results"],
                poses=[p for p in row["poses"] if p["tick"]==first])
    if "actuation" in row:
        frame["actuation"] = row["actuation"]
    if "server_inputs" in row:
        frame["server_inputs"] = row["server_inputs"]
    return frame


class Journal:
    def __init__(self,path,resume,header,*,background=False,prepared=False):
        self.writer = ThreadPoolExecutor(1) if background else None
        self.writer_db = None
        self.profile = Counter()
        self.pending = None
        self.pending_keys = set()
        self.uri = path.resolve().as_uri()+"?mode=rw"
        self.inputs = ServerInputs()
        if not resume and not prepared:
            path.touch(exist_ok=False)
        self.db = db = sqlite3.connect(path.resolve().as_uri()+"?mode=rw",uri=True,timeout=5)
        try:
            db.execute("PRAGMA synchronous=FULL")
            if not resume:
                db.execute("PRAGMA journal_mode=WAL")
                with db:
                    db.execute("CREATE TABLE run(header BLOB, checkpoint BLOB, summary BLOB)")
                    db.execute("INSERT INTO run(header) VALUES(?)",(pack(header),))
                    if header["manifest"]["config"].get("interactive"):
                        db.execute("CREATE TABLE live_motion(k INTEGER PRIMARY KEY,samples BLOB,checksum TEXT)")
                    if header["manifest"]["config"].get("firmware"):
                        events.create(db)
                    if header["manifest"].get("execution",{}).get("horizon"):
                        from storage.horizon import create
                        create(db)
                    db.execute("CREATE TABLE steps(k INTEGER PRIMARY KEY,t REAL,payload BLOB,checksum TEXT)")
                    db.execute("CREATE TABLE links(k INTEGER,condition TEXT,pair TEXT,reading REAL,age_ns INTEGER,risk TEXT)")
                    db.execute("CREATE TABLE requests(condition TEXT,pair TEXT,id TEXT,"
                               "PRIMARY KEY(condition,pair,id)) WITHOUT ROWID")
                    db.execute("CREATE INDEX series ON links(condition,pair,k)")
            check(db.execute("SELECT 1 FROM sqlite_master WHERE name='run'").fetchone(),
                  "Resume manifest mismatch")
            head,cp,end = db.execute("SELECT * FROM run").fetchone()
            self.header = unpack(head)
            check(end is None,"Run already completed")
            if header["manifest"]["config"].get("interactive"):
                check(digest(self.header["scene"])==header["manifest"]["scene_hash"],
                      "Interactive scene mismatch")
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

    def flush(self):
        if self.pending is not None:
            task,self.pending = self.pending,None
            task.result()
            self.pending_keys.clear()

    def stop_writer(self):
        if self.writer is not None:
            try:
                if self.writer_db is not None:
                    self.writer.submit(self.writer_db.close).result()
                    self.writer_db = None
            finally:
                self.writer.shutdown()
                self.writer = None

    def close(self):
        try:
            self.flush()
        finally:
            try:
                self.stop_writer()
            finally:
                self.db.close()

    def recover(self,networks,path_hash,trace_hash):
        for label,net in networks.items():
            snapshot(net)
            net.history = lambda pair,qid,label=label: (label,"/".join(pair),qid) in self.pending_keys or self.db.execute(
                "SELECT 1 FROM requests WHERE condition=? AND pair=? AND id=?",
                (label,"/".join(pair),qid)).fetchone()
        if self.state is None:
            return
        for label,net in networks.items():
            restore(net,self.state["networks"][label])
        # Pending packets are already in the restored inboxes. A held reading
        # retains the boundary at which the controller first consumed it.
        for label,net in networks.items():
            for obs in getattr(net,"server_inbox",[]):
                self.inputs.pending[label,tuple(obs["pair"]),obs["obs_id"]] = obs
            for pair,link in net.pairs.items():
                for obs in link.inbox:
                    self.inputs.pending[label,pair,obs["obs_id"]] = obs
        if "pending_inputs" in self.state:
            self.inputs.pending = {(label,tuple(report["pair"]),report["obs_id"]):report
                                   for label,report in self.state["pending_inputs"]}
        for label,report in self.state.get("readings",[]):
            self.inputs.latest[label,tuple(report["pair"])] = report
        for k in range(max(0,self.start-32),self.start):
            at(self.db,k)
        path_hash.restore(self.state["path"])
        trace_hash.restore(self.state["decisions"])

    def recover_live(self,control,ticks):
        """Read the exact acknowledged boundary, even if the last write preceded finalization."""
        k = self.start
        check(self.db.execute("SELECT count(*) FROM steps").fetchone()[0]==k
              and self.db.execute("SELECT count(*) FROM live_motion").fetchone()[0]==k,
              "Incomplete Interactive journal")
        if not k:
            return None
        state = self.state.get("live")
        check(state and state["drive"]["tick"]==k*ticks,"Missing Interactive checkpoint")
        payload,checksum = self.db.execute("SELECT payload,checksum FROM steps WHERE k=?",(k-1,)).fetchone()
        row = unpack(payload)
        saved = self.db.execute("SELECT samples,checksum FROM live_motion WHERE k=?",(k-1,)).fetchone()
        check(digest(row)==checksum==state["last_step"] and row["step_id"]==k-1
              and row["run_id"]==self.header["run_id"] and row["actuation"]["issued"]==state["commands"]
              and saved and digest(unpack(saved[0]))==saved[1]==digest(truck_samples(row)),
              "Damaged Interactive boundary")
        control.restore(state,k,row["t1_ns"])
        return row["poses"]

    def commit(self,row,networks,path_hash,trace_hash,*,live_state=None,ack=None):
        prepared = perf_counter()
        k = row["step_id"]
        row = dict(row,server_inputs=self.inputs.consume(row["results"],row["t0_ns"]))
        cp = dict(next=k+1,pending_inputs=[[label,r] for (label,_,_),r in self.inputs.pending.items()],
                  readings=[[label,r] for (label,_),r in self.inputs.latest.items()],
                  path=path_hash.hexdigest(),decisions=trace_hash.hexdigest(),
                  networks={label:snapshot(n) for label,n in networks.items()})
        encoded = encode(row)
        if live_state is not None:
            cp["live"] = dict(live_state,last_step=hashlib.sha256(encoded).hexdigest())
        # Freeze mutable module state before the next boundary. Queue at most one
        # transaction and keep its request IDs visible until it becomes durable.
        links = [(k,label,"/".join(d["pair"]),d["range_m"],d["age_ns"],d["risk"])
                 for label,data in row["results"].items() for d in data["decisions"]]
        requests = [(label,"/".join(d["pair"]),r["request_id"])
                    for label,data in row["results"].items() for d in data["decisions"] for r in d["requests"]]
        live = None
        if "actuation" in row:
            samples = truck_samples(row)
            live = pack(samples),digest(samples)
        # Create an immutable index from the same row, without parsing the full
        # pose/decision JSON a second time. No mutable model crosses threads.
        index = tuple(events.rows(row)) if self.header["manifest"]["config"].get("firmware") else ()
        args = k,row["scene_s"],encoded,encode(cp),links,requests,live,index
        self.profile["prepare_s"] += perf_counter()-prepared
        wait_at = perf_counter()
        self.flush()
        self.profile["wait_s"] += perf_counter()-wait_at
        self.ack_wait = 0.
        if ack is not None:
            before = perf_counter()
            ack.result()
            self.ack_wait = perf_counter()-before
        if self.writer:
            self.pending_keys.update(requests)
            self.pending = self.writer.submit(self.write_transaction,*args)
        else:
            self.write_transaction(*args)

    def write_transaction(self,k,t,row,cp,links,requests,live=None,index=()):
        began = perf_counter()
        checkpoint = b'['+cp+b',"'+hashlib.sha256(cp).hexdigest().encode()+b'"]'
        # SQLite connections stay on the thread that opened them.
        if self.writer and self.writer_db is None:
            self.writer_db = sqlite3.connect(self.uri,uri=True)
            self.writer_db.execute("PRAGMA synchronous=FULL")
        db = self.writer_db if self.writer else self.db
        payload = zlib.compress(row,1)
        saved = zlib.compress(checkpoint,1)
        self.profile["compress_s"] += perf_counter()-began
        transaction = perf_counter()
        with db:
            if index:
                db.executemany("INSERT INTO radio_events VALUES(?,?,?,?,?,?,?,?,?)",index)
            if self.header["manifest"].get("execution",{}).get("horizon"):
                from storage.horizon import release
                release(db,k)
            db.execute("INSERT INTO steps VALUES(?,?,?,?)",(k,t,payload,hashlib.sha256(row).hexdigest()))
            if live:
                db.execute("INSERT INTO live_motion VALUES(?,?,?)",(k,*live))
            db.executemany("INSERT INTO links VALUES(?,?,?,?,?,?)",links)
            db.executemany("INSERT INTO requests VALUES(?,?,?)",requests)
            db.execute("UPDATE run SET checkpoint=?",(saved,))
        self.profile["transaction_s"] += perf_counter()-transaction

    def finish(self,summary):
        self.flush()
        self.stop_writer()
        with self.db:
            self.db.execute("UPDATE run SET summary=?",(pack(summary),))
        # Finalized runs should be portable as a single file. An active live
        # reader can hold the WAL open, in which case SQLite handles cleanup.
        try:
            self.db.execute("PRAGMA journal_mode=DELETE").fetchone()
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):
                raise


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
        check(db.execute("SELECT 1 FROM sqlite_master WHERE name='run'").fetchone(),
              "No receiver checkpoint yet. Use --resume to continue.")
        blob, = db.execute("SELECT checkpoint FROM run").fetchone()
        if blob is None:
            head,end = read_header(db)
            if head["manifest"].get("execution",{}).get("horizon"):
                from storage.horizon import verify
                check(not end and not db.execute("SELECT 1 FROM steps").fetchone()
                      and head["manifest_id"]=="m"+digest(head["manifest"]),"Invalid staged run")
                verify(db,head["manifest"]["clock"]["windows"],0)
                return dict(steps=0,staged=db.execute("SELECT count(*) FROM horizon_results").fetchone()[0])
        check(blob is not None,"No checkpoint")
        cp,checksum = unpack(blob)
        check(digest(cp)==checksum,"Damaged checkpoint")
        path_hash,trace_hash = TraceHash(),TraceHash()
        head,summary = read_header(db)
        check(head["manifest_id"]=="m"+digest(head["manifest"]) and
              head["manifest"]["scene_hash"]==digest(head["scene"]),"Journal manifest mismatch")
        count = requests = links = traced = 0
        cfg = head["manifest"]["config"]
        staged = cfg.get("ideal_schedule") and head["manifest"]["execution"]["input"]=="physical"
        if staged:
            sealed = db.execute("SELECT sealed FROM propagation_meta").fetchone()[0]
            planned,filled = db.execute("SELECT count(*),count(paths) FROM propagation").fetchone()
            partial = summary is None and head["manifest"]["execution"].get("pipeline")
            check((sealed==1 and planned==filled) or (partial and sealed==0),
                  "Unsealed propagation plan")
        model = head["manifest"]["config"].get("reception_model")
        if model is not None:
            check(model in ("ideal","realistic") and head["manifest"]["execution"]["reception_model"]==model
                  and (summary is None or summary["reception_model"]==model), "Mismatched reception model")
        series = iter(db.execute("SELECT k,condition,pair,reading,age_ns,risk FROM links ORDER BY k,rowid"))
        previous = None
        for k,blob,checksum in db.execute("SELECT k,payload,checksum FROM steps ORDER BY k"):
            row = unpack(blob)
            if cfg.get("firmware"):
                clock = head["manifest"]["clock"]
                n = clock["ticks_per_window"]
                check(row["run_id"]==head["run_id"] and
                      row["t0_ns"]==boundary(k*n,clock["physics_hz"]) and
                      row["t1_ns"]==boundary((k+1)*n,clock["physics_hz"]) and
                      row["poses"][0]["tick"]==k*n and row["poses"][-1]["tick"]==(k+1)*n,
                      "Journal time boundary mismatch")
                events.verify(db,row)
            check(k==count==row["step_id"] and digest(row)==checksum,"Damaged step")
            if cfg.get("interactive"):
                from common.protocol import validate_commands
                names = [n for n in head["scene"]["tracks"] if n.startswith("forklift")]
                state = row["actuation"]
                validate_commands(state["applied"],names,k,row["t0_ns"])
                validate_commands(state["issued"],names,k+1,row["t1_ns"])
                check(state["applied"]==previous if k else not any(c["brake"] for c in state["applied"]),
                      "Control sequence mismatch")
                previous = state["issued"]
                live = db.execute("SELECT samples,checksum FROM live_motion WHERE k=?",(k,)).fetchone()
                check(live and digest(unpack(live[0]))==live[1]==digest(truck_samples(row)),
                      "Invalid Interactive motion")
            path_hash.update(encode(row["poses"]))
            trace_hash.update(encode(row["results"]))
            expected = []
            for label,data in row["results"].items():
                if model:
                    for attempt in data["attempts"]:
                        check(attempt["measurement_valid"]==(attempt["status"]=="ok")
                              and (attempt.get("reading_m") is not None)==attempt["measurement_valid"],
                              "Invalid measurement availability")
                        if cfg.get("ideal_schedule"):
                            check(len(attempt["legs"])==3,"Incomplete Ideal exchange")
                        for phase,leg in enumerate(attempt["legs"]):
                            check(leg["reception_model"]==model and leg["crc_checked"]==("crc_ok" in leg),
                                  "Mismatched receiver evidence")
                            if model=="ideal":
                                check(not attempt["retry"],"Unexpected Ideal retry")
                                if head["manifest"]["config"].get("ideal_schedule"):
                                    from storage.legacy import ideal_times
                                    times = ideal_times(cfg,attempt["at_ns"])
                                    pair = attempt["pair"]
                                    check(leg["name"]==("poll","response","final")[phase]
                                          and leg["tx_ns"]==times[phase]
                                          and leg["scene_ns"]==cfg["start_s"]*10**9+times[phase]
                                          and (leg["tx"],leg["rx"])==(pair[phase%2],pair[1-phase%2]),
                                          "Invalid fixed Ideal transmission")
                                    if staged:
                                        stored = db.execute("SELECT k,scene_ns,tx,rx,checksum,paths FROM propagation "
                                                            "WHERE seq=?",(traced,)).fetchone()
                                        key = (k,leg["scene_ns"],leg["tx"],leg["rx"])
                                        expected_path = [leg["tx_m"],leg["rx_m"],leg["propagation"]]
                                        check(stored and stored[:4]==key and stored[4]==digest([*key,expected_path])
                                              and unpack(stored[5])==expected_path,"Propagation record mismatch")
                                        traced += 1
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
        if cfg.get("firmware"):
            check(not db.execute("SELECT 1 FROM radio_events WHERE k<0 OR k>=?",(count,)).fetchone(),
                  "Unexpected radio event window")
            if cfg.get("system"):
                missing = db.execute("""SELECT 1 FROM radio_events e
                    LEFT JOIN radio_events p ON p.condition=e.condition AND p.id=e.parent
                    WHERE e.parent IS NOT NULL AND (p.id IS NULL OR p.ns>e.ns OR p.k>e.k)
                    LIMIT 1""").fetchone()
                check(not missing, "Missing or noncausal radio event parent")
        if head["manifest"].get("execution",{}).get("horizon"):
            from storage.horizon import verify
            verify(db,head["manifest"]["clock"]["windows"],count)
        check(next(series,None) is None,"Unexpected journal link")
        if summary is not None:
            check(not staged or traced==planned,"Propagation count mismatch")
            check(summary["steps"]==count==head["manifest"]["clock"]["windows"] and
                  summary["run_id"]==head["run_id"] and summary["manifest_id"]==head["manifest_id"] and
                  summary["path_sha256"]==cp["path"] and summary["decisions_sha256"]==cp["decisions"],
                  "Journal summary mismatch")
        check(db.execute("SELECT count(*) FROM requests").fetchone()[0]==requests,"Request count")
        check(count==cp["next"] and path_hash.hexdigest()==cp["path"] and
              trace_hash.hexdigest()==cp["decisions"],"Journal hash mismatch")
        return dict(steps=count,links=links,requests=requests,path_sha256=cp["path"],decisions_sha256=cp["decisions"])


class JournalFrames:
    """Read only selected steps. Keep decompressed poses out of the replay index."""
    def __init__(self, db, count, rate):
        self.db, self.count, self.rate = db, count, rate
        self.current = None
        self.legacy = ServerInputs()
        self.next_legacy = 0

    def __len__(self):
        return self.count

    def __getitem__(self, k):
        if k < 0:
            k += self.count
        if not 0 <= k < self.count:
            raise IndexError(k)
        if self.current is None or self.current["k"] != k:
            self.current = at(self.db,k)
        return self.current

    def inputs(self, k):
        frame = self[k]
        now = boundary(k,self.rate)
        if "server_inputs" not in frame:
            # Older journals lack snapshots. Rebuild only when inspecting their sensors.
            if k < self.next_legacy:
                self.legacy, self.next_legacy = ServerInputs(), 0
            for i in range(self.next_legacy,k+1):
                item = frame if i == k else at(self.db,i)
                frame["server_inputs"] = self.legacy.consume(item["results"],boundary(i,self.rate))
            self.next_legacy = k+1
        return now, frame["server_inputs"]

    def history(self, condition, pair, k, limit=600):
        return [row[0] for row in self.db.execute(
            "SELECT reading FROM links WHERE condition=? AND pair=? AND k BETWEEN ? AND ? ORDER BY k",
            (condition,"/".join(pair),max(0,k-limit+1),k))]

    def close(self):
        self.db.close()


def recording(path):
    """Desktop replay owns this read-only connection until the recording closes."""
    db = read_db(path)
    try:
        head,summary = read_header(db)
        cfg = head["manifest"]["config"]
        if head["scene"].get("usd_assets"):
            check(head["manifest_id"]=="m"+digest(head["manifest"]) and
                  digest(head["scene"])==head["manifest"]["scene_hash"],"Recording scene mismatch")
        if summary is None:
            check(cfg.get("schedule_id"),"Incomplete recording. Resume the simulation before replay.")
            # Pin a committed prefix, never the future schedule or a pending radio report.
            last = db.execute("SELECT max(k) FROM steps").fetchone()[0]
            check(last is not None,"The first decision is still being calculated.")
            summary = dict(steps=last+1, partial=True, run_id=head["run_id"],
                           runs=dict.fromkeys(at(db,last)["results"]))
        count = summary["steps"]
        check(count > 0 and (summary.get("partial") or db.execute("SELECT max(k) FROM steps").fetchone()[0] == count-1),
              "Incomplete SQLite timeline")
        frames = JournalFrames(db,count,cfg["rate_hz"])
        return dict(scene=head["scene"],frames=frames,config=cfg,options=head["options"],
                    mode=head["mode"],summary=summary)
    except BaseException:
        db.close()
        raise
