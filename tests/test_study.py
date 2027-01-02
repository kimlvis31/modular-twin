"""Independent study oracles. Run through tests/run_tests.py."""
from contextlib import closing
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from evaluation.episodes import Intervals,Risk,Rules,risk_rows
from evaluation.experiments import arguments_for,expand,run
from evaluation.report import describe,compare,FIELDS,paired
from evaluation.study import database,read_db


def hit(gap):
    return dict(clearance_m=gap)


def row(seed,profile,metric=1):
    return dict(id=profile+str(seed),profile=profile,site="a2_base",schedule_hash="s",
                origin_s=0,simulation_s=2,seed=seed,rules={},version="v",mode="batch",
                path_hash="motion",**{key:metric for key in FIELDS})


class Study(unittest.TestCase):
    def test_hysteresis_contact_censor_reentry(self):
        q = Intervals(Rules(1,2,minimum_ns=4))
        for ns,d in [(0,.9),(2,1.3),(4,2),(5,2.2),(6,.8),(7,3),(9,0),(10,3),(13,.5)]:
            q.sample(ns,{"A":hit(d)})
        e = q.finish(17)["A"]
        self.assertEqual([(r["start_ns"],r["end_ns"]) for r in e],[(0,5),(9,10),(13,17)])
        self.assertTrue(e[0]["left"])
        self.assertTrue(e[-1]["right"])
        self.assertEqual(e[1]["contact_ns"],9)
        self.assertEqual(q.max_stride,4)

    def test_concurrent_trucks_and_silence(self):
        q = Intervals(Rules(1,1))
        q.sample(0,{})
        q.sample(5,{"F1/P1":hit(.5),"F2/P1":hit(0),"F3/P1":hit(.8),"F4/P1":hit(.1)})
        q.sample(10,{})
        risk = Risk(["F1/P1","F2/P1","F3/P1","F4/P1"])
        risk.update(0,3,{})
        risk.update(3,7,{"F1/P1":"high","F3/P1":"low"})
        risk.update(7,11,{"F1/P1":"high","F2/P1":"high"})
        risk.update(11,13,{})
        risk.update(13,15,{"F3/P1":"high"})
        report,events,alerts = risk.score(q.finish(15),2)
        self.assertEqual([e["outcome"] for e in events],["detected","late","missed","unknown"])
        self.assertEqual([e["lead_ns"] for e in events],[2,-2,None,None])
        self.assertEqual((len(alerts),report["contacts"],report["false_alarms"]),(3,1,1))
        self.assertEqual(report["safe_pair_ns"],40)
        self.assertEqual(report["known_pair_ns"],18)
        self.assertEqual(report["on_time_recall"],.25)
        self.assertEqual(report["recall"],.5)
        self.assertEqual(report["missed"],1)

    def test_controls_and_anchors(self):
        owners = {**{str(i):"F1" for i in range(4)},"t":"P1"}
        rows = [dict(pair=[str(i),"t"],risk=v) for i,v in enumerate(["low","high","high","low"])]
        self.assertEqual(risk_rows(rows,owners),{"F1/P1":"high"})
        for r in rows:
            r["stale"] = True
        self.assertFalse(risk_rows(rows,owners))
        risk = Risk(["F1/P1"])
        risk.update(0,10,{})
        report,*_ = risk.score({},0)
        self.assertIsNone(report["recall"])
        self.assertIsNone(report["precision"])
        self.assertEqual(report["unknown_fraction"],1)

    def test_one_alarm_one_episode(self):
        q = Intervals(Rules(1,1))
        for t in range(5):
            q.sample(t,{"A":hit(.5)} if t%2 else {})
        r = Risk(["A"])
        r.update(0,5,{"A":"high"})
        m,_,_ = r.score(q.finish(5),1)
        self.assertEqual((m["detected"],m["missed"],m["alarm_count"]),(1,1,1))

    def test_paired_statistics(self):
        values = [row(i,"a",i) for i in range(6)]+[row(i,"b",i+2) for i in range(5)]
        out = compare(values,"a","b",True)
        self.assertEqual(out["unpaired"],[5])
        self.assertEqual(out["statistics"]["recall"]["lower95"],2.)
        self.assertIsNone(describe([None,1])["variance"])
        self.assertIsNone(describe([1,2,3,4],True)["lower95"])
        self.assertIsNone(describe([1,2,3,4,5])["lower95"])
        with self.assertRaises(ValueError):
            compare(values+[row(1,"a")],"a","b")
        with self.assertRaises(ValueError):
            paired(values[0],values[1])
        with self.assertRaises(ValueError):
            paired(values[0],dict(values[-5],path_hash="changed"))
        self.assertTrue(paired(dict(values[0],mode="interactive"),
                               dict(values[-5],mode="interactive",path_hash="changed"))["changed_path"])

    def test_manifest_routes(self):
        base = dict(mode="batch",site="a3_base",seed=31,seconds=1,sensing="fixed")
        plan = dict(base=base,rules=dict(enter_m=1,exit_m=2),sweep=dict(site=["a2_base","a3_base"],seed=[1,2]))
        rules,rows = expand(plan)
        self.assertEqual((len(rows),rules.exit_m),(4,2))
        output = Path("out.sqlite")
        args = arguments_for(rows[0],output)
        self.assertTrue(args.time_parallel)
        self.assertEqual(args.experiment_seed,1)
        adaptive = arguments_for(dict(base,sensing="adaptive"),output)
        self.assertTrue(adaptive.window_parallel)
        interactive = arguments_for(dict(base,mode="interactive",actuation="observe"),output,"registered")
        self.assertEqual(interactive.worker_target,"registered")
        for bad in (dict(base,script="run"),dict(base,actuation="risk"),dict(base,mode="sensors"),
                    dict(base,rt={"unsupported":True}),dict(base,system="@path")):
            with self.assertRaises(ValueError):
                arguments_for(bad,output)
        with self.assertRaises(ValueError):
            expand(dict(plan,sweep=dict(seed=[1,1])))
        for a,b in ((2,1),(-1,2),(0,float("nan"))):
            with self.assertRaises(ValueError):
                Rules(a,b)

    @unittest.skipUnless(os.getenv("MT_TEST_DIR"),"Provide an isolated test directory")
    def test_queue_failure_and_cancel(self):
        target = Path(os.environ["MT_TEST_DIR"])/(uuid4().hex+".study")
        spec = dict(mode="batch",site="a2_base",seconds=1,seed=3)
        output = target.with_suffix(".runs")/"a.sqlite"
        args = arguments_for(spec,output)
        job = ("a",dict(source="1",code="2",spec=spec),output,args)
        with patch("evaluation.experiments.inputs",return_value="1"), \
             patch("evaluation.experiments.revision",return_value="2"), \
             patch("evaluation.experiments.launch",side_effect=[ValueError("bad"),InterruptedError("halt"),None]), \
             patch("evaluation.experiments.analyze",return_value=("report",{})):
            for state in ("failed","cancelled","done"):
                self.assertEqual(run(target,Rules(1,2),[job])[0]["state"],state)
        with closing(read_db(target)) as db:
            self.assertEqual(db.execute("select attempts,analysis from jobs").fetchone(),(3,"report"))
            self.assertEqual(db.execute("select count(*) from attempts").fetchone()[0],3)
        with self.assertRaises(ValueError):
            with database(target.with_suffix(".sqlite")):
                self.fail("A journal cannot be a study")
