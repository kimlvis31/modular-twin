"""Single-policy temporal execution. Deterministic PHY and forced interleavings."""
from collections import Counter
from contextlib import ExitStack, redirect_stderr
from io import StringIO
from threading import Barrier
from time import perf_counter_ns
from types import SimpleNamespace
from unittest import TestCase

from controller.experiment import DEFAULT, settings
from controller.temporal import ConfirmedTimeline, Timeline, overlap, confirmed_prefix
from main import arguments
from network.medium import Network
from network.pipeline import resolve
from test_tx_clock import Radio


class Probe(Radio):
    def __init__(self,gate=None,fail_at=None):
        super().__init__()
        self.gate,self.fail_at = gate,fail_at

    def trace(self,t,tx,rx):
        start = perf_counter_ns()
        if self.gate and not self.times:
            self.gate.wait(timeout=5)
        result = super().trace(t,tx,rx)
        self.last_interval = (start,perf_counter_ns())
        return result

    def packets(self,jobs):
        result = []
        for job in jobs:
            row = self.packet(*job)
            if job[2]["scene_ns"]==self.fail_at:
                row["status"] = "crc"
            result.append(row)
        return result


class TimeParallel(TestCase):
    def simulate(self,parallel,*,retry=False,empty=False,limit=None,model=None):
        cfg = settings(DEFAULT.with_name("dwm3001cdk.json"))
        cfg["mac"]["parallel_limit"] = 1
        cfg.update(rt_events={"seed":31},loss=0,occluded_loss=0,delay_ms=150,
                   timing=dict(fixed_ms=100),slots=2,attempt_budget=2)
        if model:
            cfg["reception_model"] = model
        if limit:
            cfg["run_attempt_budget"] = limit
        actors = dict(forklift1=[0,0,1],worker1=[3,0,1],worker2=[0,3,1])
        world = SimpleNamespace(start_s=328,at=lambda t:(actors,{}))
        radio = Probe(fail_at=328001000000 if retry else None)
        with ExitStack() as stack:
            net = Network(cfg,resolve(cfg["modules"],cfg["graph"]),"fixed",31,
                          dict(tracks=actors),stack,radio,"auto")
            if empty:
                net.book = [(p,q,r,start,0,priority) for p,q,r,start,_,priority in net.book]
            elif retry:
                pair,*rest = net.book[0]
                net.book[0] = (pair,*rest[:-1],9)
            stats = Counter()
            if parallel:
                # Both workers must enter different slots before either may complete.
                gate = Barrier(2) if not (empty or limit or model) else None
                paths = SimpleNamespace(stats=Counter(),workers=[Probe(gate),Probe(gate)],recorded=lambda k:{})
                scheduler = ConfirmedTimeline if model else Timeline
                temporal = radio.temporal = scheduler(paths,[radio],4,stack)
                stats = temporal.stats
            results = []
            for k in range(4):
                ctx = dict(run_id="case",step_id=k,t0_ns=k*10**8,t1_ns=(k+1)*10**8)
                results.append(net.step(ctx,world))
            if parallel:
                self.assertFalse(temporal.jobs)
                self.assertEqual(stats["committed_packets"],net.stats["packets"])
            return (results,net.summary()),stats

    def test_single_policy_slots(self):
        ordinary,_ = self.simulate(False)
        concurrent,stats = self.simulate(True)
        self.assertEqual(ordinary,concurrent)
        self.assertGreater(stats["rt_overlap_s"],0)
        self.assertGreater(stats["lookahead"],0)
        self.assertFalse(concurrent[0][1]["decisions"][0]["received"])
        self.assertTrue(concurrent[0][2]["decisions"][0]["received"])

    def test_retry_displaces_candidate(self):
        ordinary,_ = self.simulate(False,retry=True)
        concurrent,stats = self.simulate(True,retry=True)
        self.assertEqual(ordinary,concurrent)
        self.assertEqual(concurrent[0][0]["attempts"][1]["retry"],1)
        self.assertGreater(stats["discarded"],0)
        self.assertGreater(stats["fallbacks"],0)

    def test_idle_and_budget(self):
        for options in ({"limit":1},{"empty":True}):
            ordinary,_ = self.simulate(False,**options)
            concurrent,stats = self.simulate(True,**options)
            self.assertEqual(ordinary,concurrent)
            if "limit" in options:
                self.assertEqual(stats["matched"],1)
            else:
                self.assertEqual(concurrent[0][0]["attempts"],[])

    def test_overlap_across_idle_windows(self):
        with ExitStack() as stack:
            timeline = Timeline(SimpleNamespace(workers=[object()]),[object()],5,stack)
            timeline.tables = {k:{} for k in range(5)}
            timeline.submitted = {0:1,2:1,4:1}
            for k in range(5):
                if k%2==0:
                    timeline.accepted = [(10,30,10*k,"rx"),(15,25,10*k+1,"rx")]
                timeline.finish(k)
            self.assertAlmostEqual(timeline.stats["receiver_overlap_s"]*1e9,20.)
            self.assertFalse(timeline.previous)

    def test_overlap_counts_distinct_times(self):
        spans = [(2,12,100,"rt"),(4,11,100,"rx")]
        self.assertEqual(overlap(spans),0)
        self.assertEqual(overlap(spans+[(5,9,200,"rt"),(6,10,300,"rx")]),5)

    def test_confirmed_timeline(self):
        for model in ("ideal","realistic"):
            for opts in ({},{"limit":1},{"empty":True}):
                expected,_ = self.simulate(False,model=model,**opts)
                actual,counts = self.simulate(True,model=model,**opts)
                self.assertEqual(expected,actual)
                self.assertEqual(counts["discarded"],0)
                if not opts and model=="ideal":
                    self.assertGreater(counts["max_lead_windows"],1)
        expected,_ = self.simulate(False,model="realistic",retry=True)
        actual,stats = self.simulate(True,model="realistic",retry=True)
        self.assertEqual(expected,actual)
        self.assertEqual(actual[0][0]["attempts"][1]["retry"],1)
        self.assertEqual(stats["discarded"],0)

    def test_independent_prefix(self):
        net = SimpleNamespace(cfg={"mac":{"timeout_us":420},"retries":1},wait={},last={},order={})
        net.rank = lambda *args:Network.rank(net,*args)
        entries = [(("a","b"),"x",0,10000000,1),(("c","d"),"y",0,10000000,1)]
        self.assertEqual(len(confirmed_prefix(net,entries,1000000,2,{})),2)
        self.assertEqual(len(confirmed_prefix(net,entries,1000000,2,{"c":2100000})),1)
        entries[0] = (*entries[0][:-1],2)
        self.assertEqual(len(confirmed_prefix(net,entries,1000000,2,{})),1)

    def test_fixed_ideal_engine_limits(self):
        base = ["--batch","physical","--input","motion.sqlite","--output","run.sqlite"]
        parallel = [*base,"--time-parallel"]
        for size in (1,2,4,8):
            flags = ["--pipeline","--async-storage","--matlab-engines",str(size),"--rt-workers",str(size)]
            parsed = arguments(parallel+flags)
            self.assertTrue(parsed.pipeline and parsed.async_storage)
            self.assertEqual((parsed.matlab_engines,parsed.rt_workers),(size,size))
            args = arguments(parallel+["--matlab-engines","4","--matlab-batch-size",str(size)])
            self.assertEqual((args.matlab_engines,args.matlab_batch_size),(4,size))
        with redirect_stderr(StringIO()):
            for flags in (["--pipeline"], ["--time-parallel","--pipeline","--reception-model","realistic"],
                          ["--time-parallel","--pipeline","--reuse-channels","old.sqlite"],
                          ["--matlab-batch-size","8"], ["--time-parallel","--matlab-engines","9"],
                          ["--time-parallel","--sensing","adaptive","--matlab-engines","3"],
                          ["--time-parallel","--reception-model","realistic","--matlab-batch-size","4"],
                          ["--time-parallel","--matlab-batch-size","3"]):
                with self.assertRaises(SystemExit):
                    arguments(base+flags)

    def test_options(self):
        base = ["--rt-capture","--time-parallel","--output","result.sqlite"]
        self.assertTrue(arguments(base+["--rt-workers","2"]).time_parallel)
        with redirect_stderr(StringIO()):
            for flags in (["--serial"],["--sensing","both"],["--uwb-gpu"],["--matlab-engines","3"]):
                with self.assertRaises(SystemExit):
                    arguments(base+flags)
