"""Interactive command, worker and clock regression checks."""
from contextlib import redirect_stderr
from io import StringIO
import unittest

from common.protocol import Session, boundary, digest, frame
from controller.interactive import Control, commands
from environments.warehouse.actuation import Drive, inventory_at
from main import arguments
from worker.stage import Replay


def straight():
    path = [[0,0.,1.,0.,0.],[5,10.,1.,0.,0.]]
    return dict(scene_id="a03",grid=[],events=[],tracks={"forklift1":[]},actor_ids={"F1":"forklift1"},
                schedule=dict(tracks={"F1":path},people={}),radio_scene={"modules":{}})


class Interactive(unittest.TestCase):
    def test_restart_during_braking(self):
        scene = straight()
        original = Drive(scene,0,60,30)
        for tick in range(15):
            original.advance({"forklift1":True})
        state = original.checkpoint(15)
        resumed = Drive(scene,0,60,30)
        resumed.restore(state,15)
        for tick in range(15,91):
            for drive in (original,resumed):
                drive.advance({"forklift1":tick<45})
            self.assertEqual(original.checkpoint(tick+1),resumed.checkpoint(tick+1))
        with self.assertRaises(ValueError):
            resumed.restore(state,16)
        with self.assertRaises(ValueError):
            resumed.restore(dict(state,speed={"forklift1":31}),15)

    def test_lost_commit_ack_cannot_write(self):
        from concurrent.futures import Future
        from unittest.mock import Mock
        from storage.journal import Journal
        from collections import Counter
        store = Mock(writer=None,profile=Counter(),header={"manifest":{"config":{"firmware":True}}})
        store.inputs.consume.return_value = {}
        store.inputs.latest = {}
        store.inputs.pending = {}
        pending = Future()
        pending.set_exception(ConnectionError("No acknowledgement"))
        row = dict(step_id=0,t0_ns=0,scene_s=0,results={})
        with self.assertRaisesRegex(ConnectionError,"acknowledgement"):
            Journal.commit(store,row,{},Mock(hexdigest=lambda:"a"),Mock(hexdigest=lambda:"b"),ack=pending)
        store.write_transaction.assert_not_called()

    def test_journal_boundary(self):
        import sqlite3
        from types import SimpleNamespace
        from storage.journal import Journal, pack, truck_samples
        from contextlib import closing
        scene = straight()
        c = Control(scene,dict(policy="risk"))
        rows = [{"time_ns":0,"p_m":[0,0,0],"speed_scale":1,"held":False},
                {"time_ns":1,"p_m":[.1,0,0],"speed_scale":.5,"held":False}]
        c.observe({"forklift1":rows},commands(c.names,0,0,c.names))
        c.current = commands(c.names,1,1,c.names)
        state = c.checkpoint({"tick":6})
        row = dict(step_id=0,t1_ns=1,run_id="run",actuation=dict(issued=c.current),
                   poses=[dict(body_id="forklift1",tick=6,p_m=[1,0,0],q_wxyz=[1,0,0,0],lift_m=0.,route_s=.1)])
        samples = truck_samples(row)
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE steps(k,payload,checksum)")
            db.execute("CREATE TABLE live_motion(k,samples,checksum)")
            db.execute("INSERT INTO steps VALUES(0,?,?)",(pack(row),digest(row)))
            db.execute("INSERT INTO live_motion VALUES(0,?,?)",(pack(samples),digest(samples)))
            j = SimpleNamespace(db=db,start=1,header=dict(run_id="run"),
                                state={"live":dict(state,last_step=digest(row))})
            fresh = Control(scene,c.settings)
            self.assertEqual(Journal.recover_live(j,fresh,6),row["poses"])
            self.assertIs(fresh.active["forklift1"],fresh.episodes[0])
            self.assertEqual(fresh.current,c.current)
            db.execute("UPDATE live_motion SET checksum='bad'")
            with self.assertRaisesRegex(ValueError,"Damaged Interactive boundary"):
                Journal.recover_live(j,fresh,6)

    def test_cross_host_boundary(self):
        from controller.session import restored_pose
        row = dict(tick=6,p_m=[1,0,0],q_wxyz=[.7071067811865476,0,0,-.7071067811865476])
        other = dict(row,q_wxyz=[.7071067811865476,0,0,-.7071067811865475])
        self.assertTrue(restored_pose([row],[other]))
        self.assertFalse(restored_pose([row],[dict(other,tick=7)]))
        self.assertFalse(restored_pose([row],[dict(other,p_m=[1.00001,0,0])]))
        self.assertFalse(restored_pose([row],[dict(other,q_wxyz=[1,0,0,0])]))

    def test_gait_at_transmission_time(self):
        from environments.warehouse.usd_assets import Gait, SWING
        from environments.warehouse.hour_export import gait
        # Two steps, followed by a turn and a wait. Time is absolute.
        frames = [[0,0,0,0,0],[8,0,0,0,0],[10,1.14,0,0,0],
                  [11,1.14,0,90,0],[12,1.14,0,90,0]]
        walk = Gait(frames)
        self.assertEqual(walk.samples(),[(0,0),(480,0),(510,-1),(570,1),(600,0),(660,0),(720,0)])
        for tick,expected in [(510,-1),(570,1),(600,0),(630,0),(700,0),(540,0),
                              (525.25,-14.75/30),(0,0),(510,-1)]:
            self.assertAlmostEqual(walk.phase(tick),expected)
            self.assertEqual(walk.phase(tick),Gait(frames).phase(tick))
        self.assertEqual(SWING,{"LegR":17,"LegL":-17,"ArmR":-13,"ArmL":13})
        clip = "\n".join(gait(frames))
        for angle in (17,-17,13,-13):
            self.assertIn(f"510: {-angle}",clip)
            self.assertIn(f"570: {angle}",clip)

    def test_options(self):
        flags = ["--interactive","--warehouse","scenarios/warehouse/a03_people.json",
                 "--schedule","a3_base","--journal","live.sqlite"]
        args = arguments(flags)
        self.assertEqual((args.sensing,args.rt_workers),("fixed",1))
        live = arguments(flags+["--concurrent-radio","--rt-workers","2","--matlab-engines","4"])
        self.assertEqual((live.rt_workers,live.matlab_engines),(2,4))
        self.assertTrue(live.pipeline and not live.time_parallel)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            arguments(flags+["--concurrent-radio","--serial"])
        with redirect_stderr(StringIO()):
            self.assertTrue(arguments(flags+["--resume"]).resume)
            self.assertEqual(arguments(flags+["--reconnect","1"]).reconnect,1)
            for extra in (["--sensing","both"],
                          ["--time-parallel"],["--reuse-channels","old.sqlite"],["--rt-workers","2"]):
                with self.assertRaises(SystemExit):
                    arguments(flags+extra)

    def test_stop_and_release(self):
        scene = straight()
        drive = Drive(scene,0,60,30)
        for i in range(120):
            drive.advance({"forklift1":30<=i<90})
            t = drive.clock("forklift1")
            if i==29:
                self.assertEqual(t,.5)
            if 59<=i<90:
                self.assertAlmostEqual(t,.5+29/120)
            if i==90:
                self.assertAlmostEqual(t,.5+29/120+1/1800)
        self.assertAlmostEqual(drive.clock("forklift1"),1.)
        event = dict(truck="forklift1",leg="in",present_s=0,picked_s=.6,dropped_s=1.5,
                     cargo=3,from_m=[0,1],to_m=[3,1])
        self.assertEqual(inventory_at([event],{"forklift1":1.},2.,{"forklift1":[2,1]}),
                         {"3":["forklift1",2,1]})

    def test_brake_distance_until_route_stop(self):
        control = Control(straight(),dict(policy="risk"))
        name = "forklift1"
        def row(t,x,s):
            return dict(time_ns=t,p_m=[x,0,0],speed_scale=s,held=False)
        for k,track in enumerate([[row(0,0,1),row(1,.2,.5)], [row(1,.2,.5),row(2,.3,0)],
                                  [row(2,.3,0),row(3,.3,0)], [row(3,.3,0),row(4,.4,.1)]]):
            control.observe({name:track},commands([name],k,k,[name] if k<3 else []))
        self.assertEqual(control.episodes,[dict(body=name,start_ns=0,distance_m=.3,
                                                route_stopped_ns=2,released_ns=3)])

    def test_live_ack_and_conflicts(self):
        scene = straight()
        args = dict(engine="linear",config=dict(interactive=dict(ramp_ticks=30),
                    recorded_scene=scene,start_s=0),physics_hz=60,ticks_per_window=6,
                    manifest_id="test",scene_sha256=digest(scene))
        session = Session(Replay)
        session.handle(frame("run","sim","open",payload=args))
        interval = (0,0,boundary(6,60))
        def step(seq=0,t=0,brake=True):
            return frame("run","sim","advance",interval,dict(ticks=6,
                         commands=commands(["forklift1"],seq,t,{"forklift1"} if brake else set())))
        for msg in [step(1),step(t=1)]:
            with self.assertRaises(ValueError):
                session.handle(msg)
        result = session.handle(step())
        self.assertEqual(result["payload"]["applied"],step()["payload"]["commands"])
        self.assertEqual(result,session.handle(step()))
        self.assertEqual(session.engine.tick,6)
        with self.assertRaises(ValueError):
            session.handle(step(brake=False))
        commit = frame("run","sim","commit",interval)
        self.assertEqual(session.handle(commit),session.handle(commit))
        with self.assertRaises(ValueError):
            session.handle(step())
        session.engine.close()

    def test_risk_and_observe(self):
        scene = straight()
        scene["radio_scene"]["modules"]["A"] = {"device":"forklift1"}
        signal = dict(level="high",evaluated_ns=0,valid_until_ns=100)
        item = dict(pair=["A","P"],risk="high",stale=False,risks=[signal])
        for mode in ("risk","observe"):
            control = Control(scene,dict(policy=mode))
            self.assertFalse(control.current[0]["brake"])
            for k in range(2):
                ctx = dict(step_id=k,t0_ns=k*100,t1_ns=(k+1)*100)
                control.next(ctx,{"run":{"decisions":[item]}})
                self.assertEqual(control.current[0]["effective_ns"],ctx["t1_ns"])
                self.assertEqual(control.current[0]["brake"],mode=="risk" and k==0)

    def test_truck_yields_to_stopped_truck(self):
        scene = straight()
        scene["actor_ids"]["F2"]="forklift2"
        scene["schedule"]["tracks"]["F2"]=[[0,3.,1.,0.,0.],[5,3.,1.,0.,0.]]
        drive = Drive(scene,0,60,30)
        for _ in range(60):
            drive.advance({"forklift1":False,"forklift2":True})
        self.assertIn("forklift1",drive.held)
        self.assertLessEqual(drive.clock("forklift1"),.3)
