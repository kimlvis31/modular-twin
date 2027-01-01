"""DWM hybrid receiver, traffic, scheduling and journal cross-checks."""
import os
from pathlib import Path
import sqlite3
import unittest
from uuid import uuid4

from main import arguments
from radio.ranging import ranging
from storage.journal import audit_journal, pack, read_header
from environments.warehouse.motion import audit_motion, configure
from environments.warehouse.routes import Timeline, plan
from controller.experiment import DEFAULT, DEFAULT_DATA, experiment, settings

DWM = DEFAULT.with_name("dwm3001cdk.json")


class Hardening(unittest.TestCase):
    def test_crossing(self):
        motion = dict(settings(DWM)["motion"],crossing="yield")
        def prepare():
            return configure(plan(DEFAULT_DATA,2,"first",2),motion)
        scene = prepare()
        self.assertEqual(scene["tracks"],prepare()["tracks"])
        crossing = scene["crossings"]["worker1"]
        self.assertGreater(crossing["wait_s"],0)
        self.assertIn("forklift1",crossing["blocked_by"])
        tl = Timeline(scene)
        self.assertAlmostEqual(tl.at("worker1",49)[0][0]-tl.at("worker1",27)[0][0],12)
        def rows():
            for tick in range(27*60,50*60):
                for name in scene["tracks"]:
                    p,q = tl.at(name,tick/60)
                    yield dict(tick=tick,p_m=p,q_wxyz=q,body_id=name)
        result = audit_motion(rows(),{},motion,60,scene["grid"],lambda k:tl.cargo(k/60))
        self.assertFalse([k for k in result.get("proximity",{}) if "worker" in k])
        with self.assertRaises(ValueError):
            configure(plan(DEFAULT_DATA),dict(motion,crossing="unknown"))

    def test_inset_parking(self):
        motion = dict(settings(DWM)["motion"],parking="inset",crossing="yield")
        scene = configure(plan(DEFAULT_DATA,8,"first",8,parking_mode="inset"),motion)
        tl = Timeline(scene)
        for first,last in ((0,6),(61,69)):
            def samples():
                for tick in range(first*60,last*60):
                    for name in scene["tracks"]:
                        p,q = tl.at(name,tick/60)
                        yield dict(tick=tick,p_m=p,q_wxyz=q,body_id=name)
            result = audit_motion(samples(),{},motion,60,scene["grid"],lambda k:tl.cargo(k/60))
            self.assertFalse([k for k,v in result.get("proximity",{}).items() if v["overlap"]])

    def test_contention(self):
        cfg = settings(DEFAULT.with_name("beta.json"))
        cfg.pop("radio_profile")
        cfg.update(seconds=1,fleet=3,people=3,slots=1,attempt_budget=3,run_attempt_budget=2)
        cfg["mac"]["parallel_limit"] = 1
        s = experiment(cfg,arguments(["--warehouse","--channel","ideal"]))
        for r in s["runs"].values():
            m = r["service"]
            self.assertEqual(len(m["flows"]),9)
            self.assertGreaterEqual(m["unserved"],7)
            self.assertGreater(m["capacity_denied"],0)
            self.assertAlmostEqual(m["grant_jain"],2/9)
            self.assertEqual(m["offered"],sum(r[k] for k in ("attempts","expired","rejected","pending_requests")))
            self.assertEqual(sum(v["granted"] for v in m["flows"].values()),2)
            self.assertEqual(sum(v["ok"] for v in m["flows"].values()),r["ok"])

    @unittest.skipUnless(os.environ.get("MT_TEST_DIR"),"provide scratch directory")
    def test_audit_projection(self):
        db = Path(os.environ["MT_TEST_DIR"])/(uuid4().hex+".sqlite")
        cfg = settings(DEFAULT)
        cfg["seconds"] = 1
        s = experiment(cfg,arguments(["--warehouse","--journal",str(db)]))
        self.assertEqual(audit_journal(db)["links"],s["steps"]*len(s["runs"]))
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        _,summary = read_header(conn)
        with conn:
            conn.execute("UPDATE run SET summary=?",(pack(dict(summary,steps=9)),))
        with self.assertRaisesRegex(ValueError,"summary mismatch"):
            audit_journal(db)
        with conn:
            conn.execute("UPDATE run SET summary=?",(pack(summary),))
            conn.execute("UPDATE links SET risk='invalid' WHERE k=0")
        with self.assertRaisesRegex(ValueError,"link mismatch"):
            audit_journal(db)

    @unittest.skipUnless(os.environ.get("MT_TEST_ENGINES")=="1","use --engines")
    def test_batch_and_fallback(self):
        with ranging("matlab","auto","adaptive") as m:
            profile = settings(DWM)["radio_profile"]
            opts = dict(profile,equalizer="hybrid",direct=1.,mode="ray",snr_db=24,
                        paths=[],payload_seed=9,noise_seed=42,block_seed=15)
            jobs = [(5.,"los",dict(opts,channel_number=ch,inject_bad_crc=bad))
                    for ch in (5,9) for bad in (False,True)]
            expected = [m.packet(*job) for job in jobs]
            m.cache_clear()
            actual = m.packets(jobs+[jobs[0]])
            self.assertEqual(actual,expected+[expected[0]])
            self.assertEqual((m.calls["engine_calls"],m.calls["misses"],m.calls["hits"]),(1,4,1))
            self.assertIsNot(actual[0],actual[-1])
            for valid,bad in ((actual[0],actual[1]),(actual[2],actual[3])):
                self.assertEqual((valid["status"],valid["fallback"]),("ok",False))
                self.assertEqual((bad["status"],bad["decoder_used"],bad["fallback"]),("crc","rake",True))
                self.assertNotIn("tof_ns",bad)
            jammer = dict(seed=23,offset_ns=0,distance_m=5.,relative_db=30.,direct=1.,paths=[])
            foreign = m.packet(5.,"los",dict(opts,channel_number=9,interferers=[jammer]))
            self.assertEqual((foreign["status"],foreign["fallback"]),("foreign",False))

    @unittest.skipUnless(os.environ.get("MT_TEST_DIR") and os.environ.get("MT_STRESS")=="1",
                         "enable MT_STRESS with a scratch directory")
    def test_two_hour_resume(self):
        from unittest.mock import patch
        from storage.journal import Journal

        db = Path(os.environ["MT_TEST_DIR"])/(uuid4().hex+".sqlite")
        cfg = settings(DEFAULT)
        cfg.update(seconds=7200,rate_hz=5,policies=["fixed"])
        args = arguments(["--warehouse","--journal",str(db)])
        commit = Journal.commit
        for stop in (601,18007,35487):
            def interrupted(journal,row,*rest):
                if row["step_id"]==stop:
                    # Abort after the step, links and request rows have been inserted.
                    journal.db.execute("CREATE TEMP TRIGGER interrupt BEFORE UPDATE ON run "
                                       "BEGIN SELECT RAISE(ABORT,'planned interruption'); END")
                return commit(journal,row,*rest)
            with patch.object(Journal,"commit",interrupted):
                with self.assertRaisesRegex(sqlite3.IntegrityError,"planned interruption"):
                    experiment(cfg,args)
            self.assertEqual(audit_journal(db)["steps"],stop)
            args.resume = True
        resumed = experiment(cfg,args)
        self.assertEqual(resumed["resumed_at"],35487)
        self.assertEqual(audit_journal(db)["steps"],36000)
        continuous = experiment(cfg,arguments(["--warehouse"]))
        for key in ("path_sha256","decisions_sha256","runs"):
            self.assertEqual(resumed[key],continuous[key],key)

    @unittest.skipUnless(os.environ.get("MT_STRESS")=="1","enable MT_STRESS")
    def test_device_matrix(self):
        from unittest.mock import patch
        from network.medium import Network

        step = Network.step
        def checked(net,ctx,world):
            row = step(net,ctx,world)
            self.assertLessEqual(len(row["attempts"]),net.budget)
            used = set()
            for a in row["attempts"]:
                for tag in a["pair"]:
                    key = a["slot"],tag
                    self.assertNotIn(key,used)
                    used.add(key)
            for device in row["devices"].values():
                self.assertEqual(sum(device["durations_ns"].values()),ctx["t1_ns"]-ctx["t0_ns"])
            return row
        for n in (1,2,4,8):
            for slots,limit in ((1,8),(4,8),(4,1),(8,1)):
                with self.subTest(n=n,slots=slots,limit=limit):
                    cfg = settings(DEFAULT.with_name("beta.json"))
                    cfg.pop("radio_profile")
                    cfg.update(seconds=3,fleet=n,people=n,slots=slots,attempt_budget=n*slots,policies=["fixed"])
                    cfg["mac"]["parallel_limit"] = limit
                    with patch.object(Network,"step",checked):
                        s = experiment(cfg,arguments(["--warehouse","--channel","ideal"]))
                    for r in s["runs"].values():
                        m = r["service"]
                        self.assertEqual(len(m["flows"]),n*n)
                        self.assertEqual(sum(v["ok"] for v in m["flows"].values()),r["ok"])
                        self.assertTrue(0<m["grant_jain"]<=1)
