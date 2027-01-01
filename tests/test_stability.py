"""Phase 24.1–24.9. Small independent oracles and an optional real receiver."""
from contextlib import ExitStack
from collections import Counter
import json
import math
import os
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch
from uuid import uuid4

from main import arguments
from evaluation import metrics
from network import packets
from environments.warehouse.geometry import Window, attach, interpolate, pallet
from network.pipeline import resolve
from storage.journal import audit_journal, Journal, TraceHash, read_header
from network.medium import Network, blocked
from controller.experiment import DEFAULT, experiment, settings

BETA = DEFAULT.with_name("beta.json")
A = ("forklift1","worker1")
B = ("forklift1","worker2")


def pose(name,t,x,y=0,yaw=0):
    return dict(time_ns=t,body_id=name,p_m=[x,y,1.],q_wxyz=[math.cos(yaw/2),0,0,math.sin(yaw/2)])


def context(k):
    return dict(run_id="sim",step_id=k,t0_ns=k*10**8,t1_ns=(k+1)*10**8)


class Receiver:
    def __init__(self,fail=0):
        self.calls = []
        self.fail = fail

    def packet(self,d,channel,o):
        self.calls.append(o)
        return dict(status="crc" if len(self.calls)==self.fail else "ok",
                    air_ns=packets.AIR,tof_ns=d/packets.C)


class Stability(unittest.TestCase):
    def scenario(self,people=1,fail=0,budget=2,reverse=False):
        cfg = settings(BETA)
        cfg.update(people=people,attempt_budget=budget,loss=0.,occluded_loss=0.)
        cfg["radio_profile"].update(jitter_ns=0,clock_ppm=[0,0])
        actors = list(A)+(["worker2"] if people==2 else [])
        if reverse:
            actors.reverse()
        scene = dict(grid=[[-1]],events=[],tracks={n:[] for n in actors})
        attach(scene,cfg)
        stack = ExitStack()
        self.addCleanup(stack.close)
        net = Network(cfg,resolve(cfg["modules"],cfg["graph"]),"fixed",31,scene,stack,Receiver(fail),"auto")
        def window(k):
            rows = [pose(n,t,t*5e-9 if n==A[0] else 2.,2 if n=="worker2" else 0)
                    for t in [k*10**8,(k+1)*10**8] for n in actors]
            return Window(scene,rows,0)
        return net,window

    def test_slot_batch_isolation(self):
        # Packet order may change across slots. Failures depend on packet seeds,
        # never on the order in which the receiver happens to be called.
        def simulate(batch, retry):
            net,window = self.scenario(people=2)
            net.cfg["mac"]["parallel_limit"] = 1
            net.measure.batch_slots = batch
            if retry:
                pair,qid,n,t,deadline,_ = net.book[0]
                net.book[0] = pair,qid,n,t,deadline,10
            fail = packets.stream(net.seed,A,1_000_000,"payload") if retry else -1
            groups = []
            def receive(jobs):
                groups.append(len(jobs))
                return [dict(status="crc" if opts["payload_seed"]==fail else "ok",
                             air_ns=packets.AIR,tof_ns=13.) for _,_,opts in jobs]
            net.measure.packets = receive
            rows = [net.step(context(k),window(k)) for k in range(4)]
            return rows,net.summary(),groups
        for retry in (False,True):
            serial = simulate(False,retry)
            grouped = simulate(True,retry)
            self.assertEqual(serial[:2],grouped[:2])
            self.assertIn(2,grouped[2])
            attempts = grouped[0][0]["attempts"]
            self.assertEqual([a["pair"] for a in attempts],[A,A if retry else B])
            self.assertEqual(attempts[-1]["retry"],int(retry))
            if retry:
                self.assertEqual([leg["name"] for leg in attempts[0]["legs"]],["poll"])
                self.assertEqual(attempts[-1]["legs"][0]["tx_ns"],2_000_000)
                self.assertNotEqual(attempts[0]["legs"][0]["noise_seed"],
                                    attempts[-1]["legs"][0]["noise_seed"])
            delivered = {}
            for k,row in enumerate(grouped[0]):
                for decision in row["decisions"]:
                    for oid in decision["received"]:
                        self.assertLessEqual(delivered.pop(oid),context(k)["t0_ns"])
                for a in row["attempts"]:
                    if "report" in a:
                        r = a["report"]
                        self.assertEqual(r["available_ns"],a["completed_ns"]+5_000_000)
                        delivered[r["obs_id"]] = r["available_ns"]

    @unittest.skipUnless(os.environ.get("MT_TEST_GPU")=="1","set MT_TEST_GPU=1 on a MATLAB GPU host")
    def test_gpu_retry_timing(self):
        from radio.ranging import ranging
        from types import SimpleNamespace

        def run(batch):
            net,window = self.scenario(people=2)
            dwm = settings(DEFAULT.with_name("dwm3001cdk.json"))
            for field in ("device","radio_profile","propagation","mac","energy"):
                net.cfg[field] = dwm[field]
            net.cfg["mac"]["parallel_limit"] = 1
            net.cfg["propagation"].update(planes=[],shadow_db=0)
            pair,qid,n,t,deadline,_ = net.book[0]
            net.book[0] = pair,qid,n,t,deadline,10
            fail = packets.stream(net.seed,A,1_000_000,"payload")
            with ranging("matlab","auto","peak",1,gpu_batch=batch) as m:
                def receive(jobs):
                    # Corrupt only the first poll. The next slot must discard B's prepared result.
                    return m.packets([(d,ch,dict(o,inject_bad_crc=o["payload_seed"]==fail))
                                      for d,ch,o in jobs])
                net.measure = SimpleNamespace(batch_slots=batch,packets=receive)
                first = net.step(context(0),window(0))
                second = net.step(context(1),window(1))
                if batch:
                    self.assertGreater(m.calls["gpu_batches"],0)
            missed,retry = first["attempts"]
            self.assertEqual((missed["failure"],len(missed["legs"])),("crc",1))
            self.assertEqual((retry["pair"],retry["retry"],retry["status"]),(A,1,"ok"))
            self.assertEqual(retry["at_ns"],2_000_000)
            report = retry["report"]
            self.assertEqual(report["available_ns"],retry["completed_ns"]+5_000_000)
            self.assertTrue(all(not d["received"] for d in first["decisions"]))
            self.assertEqual([oid for d in second["decisions"] for oid in d["received"]],[report["obs_id"]])
            return ([(l["name"],l["tx_ns"],l.get("rx_ns"),l["status"],l["noise_seed"])
                     for a in first["attempts"] for l in a["legs"]],
                    report["available_ns"],first["devices"],second["decisions"])

        self.assertEqual(run(False),run(True))

    def test_matlab_dispatch(self):
        from radio.ranging import _dispatch
        from concurrent.futures import Future
        class Engine:
            def result(self,data,background):
                if not background:
                    return data
                reply=Future()
                reply.set_result(data)
                return reply
            def mt_batch(self,rows,receiver,background=False):
                return self.result(json.dumps([row["settings"] for row in json.loads(rows)]),background)
            def mt_dwm(self,d,model,receiver,settings,background=False):
                return self.result(settings,background)
        keys = [(i,"los",str(i),True) for i in range(7)]
        for count in (1,2,4,8):
            for size in (0,1,2,5,7):
                calls = Counter()
                values = _dispatch([Engine() for _ in range(count)],keys[:size],"peak",calls)
                self.assertEqual([values[k] for k in keys[:size]],list(map(str,range(size))))
                self.assertEqual(calls["engine_calls"],min(count,size))

        configs = [dict(channel_number=5,scene_ns=328000000001+i,rays=[[1e-9,1.,-.1]]*i)
                   for i in range(4)]
        keys = [(i,"los",json.dumps(config),True) for i,config in enumerate(configs)]
        values = _dispatch([Engine(),Engine()],keys,"peak",Counter())
        self.assertEqual([values[key] for key in keys],configs)

    def test_scene_time(self):
        _,window = self.scenario()
        pos,boxes = window(0).at(8000000)
        self.assertAlmostEqual(pos[A[0]][0]-.45,.04,delta=1e-6)
        self.assertTrue(blocked([0,66,1],[0,69,1],boxes["wall0"]))
        self.assertFalse(blocked([0,66,3],[0,69,3],boxes["wall0"]))
        q = math.sqrt(.5)
        x,y,z = pallet("lift",0,0,{"lift":([1,2,0],[q,0,0,q])},True)
        self.assertLess(math.dist([x,y,z],[1,3.69,.24]),1e-6)
        rot = ((x,y),((0,1),(-1,0)),(.45,.4),z,z+.86)
        self.assertTrue(blocked([0,4.12,1],[2,4.12,1],rot))
        self.assertFalse(blocked([0,4.15,1],[2,4.15,1],rot))
        a,b = [pose("a",t,0,yaw=math.radians(y)) for t,y in ((0,179),(10,-179))]
        self.assertAlmostEqual(abs(interpolate(a,b,5)["q_wxyz"][-1]),1.)

    def test_packet_clock(self):
        net,window = self.scenario()
        a, = net.step(context(0),window(0))["attempts"]
        p,r,f = a["legs"]
        self.assertEqual(p["tx_ns"],1000000)
        self.assertAlmostEqual(p["tx_m"][0],.455,delta=1e-6)
        self.assertAlmostEqual(r["rx_m"][0],.45+5e-9*r["arrival_ns"],delta=1e-6)
        for first,second,turn in ((p,r,100000),(r,f,150000)):
            self.assertEqual(second["tx_ns"]-first["rx_ns"],131283+turn)
        self.assertEqual(a["report"]["available_ns"],a["completed_ns"]+5000000)
        self.assertEqual(net.step(context(1),window(1))["decisions"][0]["age_ns"],99000000)

    def test_common_channel(self):
        net,window = self.scenario()
        world = window(0)
        other,_ = self.scenario(reverse=True)
        other.policy = "adaptive"
        left,right = [n.step(context(0),world)["attempts"][0]["legs"] for n in (net,other)]
        self.assertEqual(left,right)
        self.assertEqual(len({l[k+"_seed"] for l in left for k in ("jitter","noise","payload","drop")}),12)
        _,_,_,rf,_ = packets.path(world,net.cfg,31,*A,1000000,"nlos")
        self.assertEqual(rf["direct"],0)
        self.assertNotEqual(packets.stream(31,A,1000000,"noise"),packets.stream(31,A,2000000,"noise"))

    def test_priority_budget(self):
        for reverse in (False,True):
            net,window = self.scenario(people=2,budget=1,reverse=reverse)
            net.book = [(A,"a",0,0,15000000,1),(B,"b",0,0,15000000,2)]
            if reverse:
                net.book.reverse()
            one, = net.step(context(0),window(0))["attempts"]
            self.assertEqual(one["pair"],B)
            self.assertEqual(net.stats["budget_denied"],1)
            net.book = [(p,"q",0,100000000,115000000,1) for p in (B,A)]
            two, = net.step(context(1),window(1))["attempts"]
            self.assertEqual(two["pair"],A)
        net,window = self.scenario(people=2)
        a,b = net.step(context(0),window(0))["attempts"]
        self.assertGreater(b["at_ns"],a["completed_ns"])

    def test_failed_legs(self):
        for j in range(1,4):
            net,window = self.scenario(fail=j)
            out = net.step(context(0),window(0))
            a = out["attempts"][0]
            self.assertNotIn("report",a)
            self.assertEqual(a["failure"],"crc")
            self.assertEqual(a["airtime_ns"],j*131283)
            driver = A[(j-1)%2]
            for tag,dev in out["devices"].items():
                durations = dev["durations_ns"]
                self.assertEqual(sum(durations.values()),100000000)
                self.assertEqual(durations.get("timeout",0),420000 if tag==driver else 0)
                currents = dict(sleep=.002,wake=6,tx=30,rx=45,idle=.04,timeout=45,process=8)
                self.assertAlmostEqual(dev["energy_mj"],3e-9*sum(currents[k]*t for k,t in durations.items()),delta=1e-8)
            self.assertEqual(len(out["attempts"]),2 if j<3 else 1)
            if j<3:
                self.assertEqual(out["attempts"][1]["retry"],1)
        net,window = self.scenario(fail=1,budget=1)
        self.assertEqual(len(net.step(context(0),window(0))["attempts"]),1)
        self.assertEqual(net.summary()["evaluation"]["availability"],0.)

    def test_aging_and_deadlines(self):
        net,window = self.scenario(people=2,budget=1)
        done = []
        for k in range(4):
            t = k*100000000
            net.book = [(A,"fast",0,t,t+15000000,3),(B,"slow",0,t,t+15000000,1)]
            a, = net.step(context(k),window(k))["attempts"]
            done.append(a["pair"])
        self.assertIn(B,done)
        net,window = self.scenario()
        net.book = [(A,"early",0,0,1200000,1)]
        a, = net.step(context(0),window(0))["attempts"]
        self.assertEqual(a["status"],"overrun")
        self.assertNotIn("report",a)
        self.assertEqual(a["airtime_ns"],3*131283)
        self.assertEqual(net.summary()["failure_reasons"],{"deadline":1})

    def test_interference(self):
        from radio.propagation import captured
        mac = settings(BETA)["mac"]
        pair = ("forklift2","worker2")
        positions = {A[0]:[0.,0,1],A[1]:[1.,0,1],pair[0]:[0.,.1,1],pair[1]:[1.,.1,1]}
        active = [dict(pair=p) for p in (A,pair)]
        losses = {A:0.,pair:0.}
        low = captured(active[0],active,positions,mac,losses)
        losses.update({(A[0],pair[1]):30.,(A[1],pair[0]):30.})
        self.assertGreater(captured(active[0],active,positions,mac,losses),low+20)
        n,window = self.scenario()
        world = window(0)
        p = packets.path(world,n.cfg,31,*A,0,"auto")[-2]
        world.start_s = 10
        q = packets.path(world,n.cfg,31,*A,0,"auto")[-2]
        self.assertNotEqual(p["block_seed"],q["block_seed"])

    def test_unconditional_metrics(self):
        data = {}
        for i,(truth,risk,v) in enumerate([(3,"unknown",None),(3,"high",2),(1,"high",1),
                                             (4,"unknown",None),(1,"unknown",None)]):
            d = dict(range_m=v,age_ns=1000000*i if i else None,risk=risk,
                     states=[dict(valid=True,p_m=[v,0,0],frame_id="radial_forklift1")] if v else [])
            metrics.evaluate(data,A,i*10,(i+1)*10,d,truth,2)
        s = metrics.summary(data,Counter(ok=2,attempts=4),3.,50)
        for k,v in dict(samples=5,availability=.4,max_outage_ns=20,mean_aoi_ns=2500000,
                        p95_aoi_ms=4,age_coverage=.8,radial_rmse_m=math.sqrt(.5),episodes=2,missed=1,
                        miss_rate=.5,false_alarm_rate=1/3,mean_lead_ns=10,unknown_rate=.6,
                        success_rate=.5,mj_per_success=1.5).items():
            self.assertAlmostEqual(s[k],v,delta=1e-8)

    @unittest.skipUnless(os.environ.get("MT_TEST_DIR"),"provide scratch directory")
    def test_checkpoint_bound(self):
        path = Path(os.environ["MT_TEST_DIR"])/(uuid4().hex+".sqlite")
        cfg = settings(DEFAULT)
        cfg.update(seconds=5)
        args = arguments(["--warehouse","--journal",str(path)])
        result = experiment(cfg,args)
        report = audit_journal(path)
        self.assertEqual(report["decisions_sha256"],result["decisions_sha256"])
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        header,_ = read_header(db)
        self.assertIn("python",header["manifest"]["runtime"])
        db.execute("UPDATE run SET summary=NULL")
        db.commit()
        j = Journal(path,True,header)
        self.addCleanup(j.close)
        net,window = self.scenario()
        for i in range(40):
            net.step(context(i),window(i))
        self.assertLessEqual(len(net.seen),1)
        label,pair,qid = db.execute("SELECT condition,pair,id FROM requests LIMIT 1").fetchone()
        j.recover({label:net},TraceHash(),TraceHash())
        with self.assertRaisesRegex(ValueError,"Duplicate request"):
            net.remember(tuple(pair.split("/")),qid,10**12)
        from storage import journal
        with patch.object(journal,"at",wraps=journal.at) as read:
            j.recover({},TraceHash(),TraceHash())
            self.assertEqual(read.call_count,32)
        db.execute("UPDATE steps SET checksum='damaged' WHERE k=0")
        db.commit()
        j.recover({},TraceHash(),TraceHash())
        with self.assertRaises(ValueError):
            audit_journal(path)
        db.execute("UPDATE steps SET checksum='damaged' WHERE k=?",(result["steps"]-1,))
        db.commit()
        with self.assertRaises(ValueError):
            j.recover({},TraceHash(),TraceHash())

    def test_config(self):
        for key,value in [("mac",None),("attempt_budget",0),("attempt_budget",3)]:
            cfg = settings(BETA)
            if value is None:
                del cfg[key]
            else:
                cfg[key] = value
            original = Path.read_text
            with patch.object(Path,"read_text",lambda p,**kw: json.dumps(cfg) if p==BETA else original(p,**kw)):
                with self.assertRaises(ValueError):
                    settings(BETA)
        with self.assertRaises(ValueError):
            experiment(settings(BETA),arguments(["--warehouse","--channel","ideal"]))

    @unittest.skipUnless(os.environ.get("MT_TEST_ENGINES")=="1","use --engines")
    def test_receiver(self):
        from radio.ranging import ranging
        with ranging("matlab","auto","adaptive") as m:
            opts = dict(payload_seed=1,noise_seed=2,block_seed=3,paths=[],direct=1.,mode="ray",
                        threshold=.2,sync_min=.08,snr_db=22)
            for changes,status in [({},"ok"),({"inject_bad_crc":True},"crc"),({"direct":0},"no_signal"),
                                   ({"snr_db":-55},"sync")]:
                r = m.packet(5,"los",opts|changes)
                self.assertEqual(r["status"],status)
                self.assertEqual("tof_ns" in r,status=="ok")
                self.assertEqual(r["air_ns"],131283)
            net,window = self.scenario()
            net.measure = m
            net.cfg["propagation"]["planes"] = [dict(axis=0,at_m=50,span_m=[[5,6],[1,2]],material="metal")]
            a, = net.step(context(0),window(0))["attempts"]
            self.assertEqual(a["status"],"ok")
            self.assertEqual(len(a["legs"]),3)
