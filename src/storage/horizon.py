"""Durable fixed schedule and restartable radio work in the run journal."""
from common.protocol import check, digest
from storage.journal import pack, unpack


def create(db):
    db.execute("""CREATE TABLE horizon_plan(
        k INTEGER PRIMARY KEY, schedule BLOB NOT NULL, checksum TEXT NOT NULL,
        sessions INTEGER NOT NULL, result_hash TEXT)""")
    db.execute("""CREATE TABLE horizon_results(
        k INTEGER PRIMARY KEY, payload BLOB NOT NULL)""")
    db.execute("""CREATE TABLE horizon_jobs(
        k INTEGER, slot INTEGER, seq INTEGER, request TEXT, payload BLOB, checksum TEXT,
        PRIMARY KEY(k,slot,seq)) WITHOUT ROWID""")
    db.execute("CREATE TABLE horizon_seal(windows INTEGER, checksum TEXT)")


def release(db,k):
    # Evict only after the ordered step and its checkpoint are in this transaction.
    check(db.execute("DELETE FROM horizon_results WHERE k=?",(k,)).rowcount==1,
          "Missing staged radio window")


def verify(db,windows,committed):
    from storage.journal import TraceHash
    chain = TraceHash()
    count = 0
    for k,blob,key,size,result in db.execute("SELECT * FROM horizon_plan ORDER BY k"):
        value = unpack(blob)
        check(k==count and digest([k,value])==key and len(value)==size,"Damaged fixed schedule")
        chain.update(key.encode())
        staged = db.execute("SELECT payload FROM horizon_results WHERE k=?",(k,)).fetchone()
        if k<committed:
            check(result and not staged,"Inconsistent committed radio window")
        elif result:
            check(staged and digest([key,unpack(staged[0])])==result,"Damaged staged radio window")
        else:
            check(not staged,"Unsealed radio result")
        count += 1
    seal = db.execute("SELECT * FROM horizon_seal").fetchall()
    check(count==windows and seal==[(windows,chain.hexdigest())],"Incomplete fixed schedule")
    check(not db.execute("SELECT 1 FROM horizon_results WHERE k<0 OR k>=?",(windows,)).fetchone(),
          "Unexpected staged result")
    for k,slot,seq,request,blob,key in db.execute("SELECT * FROM horizon_jobs"):
        plan = db.execute("SELECT sessions,result_hash FROM horizon_plan WHERE k=?",(k,)).fetchone()
        check(plan and plan[1] is None and 0<=slot<plan[0] and committed<=k<windows
              and digest([k,slot,seq,request,unpack(blob)])==key,
              "Damaged pending radio work")


class Work:
    def __init__(self,db):
        self.db = db
        self.dirty = 0

    def plan(self,windows,stream,check_cancelled):
        from storage.journal import TraceHash
        if self.db.execute("SELECT 1 FROM horizon_seal").fetchone():
            return
        chain = TraceHash()
        with self.db as db:
            # An interrupted plan has no usable RF work.
            db.execute("DELETE FROM horizon_plan")
            for k,value in enumerate(stream):
                if k%64==0:
                    check_cancelled()
                key = digest([k,value])
                chain.update(key.encode())
                db.execute("INSERT INTO horizon_plan VALUES(?,?,?,?,NULL)",(k,pack(value),key,len(value)))
            check(k+1==windows,"Unexpected fixed schedule length")
            db.execute("INSERT INTO horizon_seal VALUES(?,?)",(windows,chain.hexdigest()))

    def tasks(self,k):
        blob,key,result = self.db.execute(
            "SELECT schedule,checksum,result_hash FROM horizon_plan WHERE k=?",(k,)).fetchone()
        value = unpack(blob)
        check(digest([k,value])==key,"Fixed schedule checksum mismatch")
        return value,key,result

    def flush(self):
        self.db.commit()
        self.dirty = 0

    def complete(self,k,key,output):
        with_hash = digest([key,output])
        self.db.execute("INSERT INTO horizon_results VALUES(?,?)",(k,pack(output)))
        self.db.execute("UPDATE horizon_plan SET result_hash=? WHERE k=?",(with_hash,k))
        self.db.execute("DELETE FROM horizon_jobs WHERE k=?",(k,))
        self.dirty += 1
        if self.dirty>=16:
            self.flush()

    def result(self,k):
        plans,key,checksum = self.tasks(k)
        row = self.db.execute("SELECT payload FROM horizon_results WHERE k=?",(k,)).fetchone()
        check(bool(row),"Missing fixed results")
        output = unpack(row[0])
        check(digest([key,output])==checksum,"Damaged staged radio window")
        return plans,output

    def replay(self,k,slot,stream,stats):
        """Rebuild coroutine state from durable replies without recomputing the PHY."""
        previous = self.db.execute(
            "SELECT seq,request,payload,checksum FROM horizon_jobs WHERE k=? AND slot=? ORDER BY seq",
            (k,slot)).fetchall()
        seq = 0
        value = None
        while True:
            try:
                kind,job = stream.send(value)
            except StopIteration as stop:
                check(seq>=len(previous),"Unconsumed radio work")
                return stop.value
            key = digest([kind,job])
            if seq<len(previous):
                number,request,blob,checksum = previous[seq]
                data = unpack(blob)
                check(number==seq and key==request and digest([k,slot,seq,key,data])==checksum,
                      "Inconsistent radio checkpoint")
                stats["restored_"+kind] += 1
                value = {(a,b):reply for a,b,reply in data} if kind=="trace" else data
            else:
                value = yield kind,job
                data = [[a,b,v] for (a,b),v in value.items()] if kind=="trace" else value
                self.db.execute("INSERT INTO horizon_jobs VALUES(?,?,?,?,?,?)",
                    (k,slot,seq,key,pack(data),digest([k,slot,seq,key,data])))
                self.dirty += 1
                if self.dirty>=64:
                    self.flush()
            seq += 1
