"""Concurrency is restricted to independent, confirmed radio work."""
from collections import Counter
from contextlib import ExitStack
from types import SimpleNamespace
from unittest import TestCase
from controller.temporal import Timeline
from controller.propagation import execute
from test_tx_clock import Radio


class TimeParallel(TestCase):
    def test_concurrent_confirmed_and_failure(self):
        def stream(i):
            paths = yield "trace",(i,["tx"],["rx"])
            answer, = yield "receive",[(1,"los",{"payload":str(i)})]
            return answer["decoded_hex"],paths["tx","rx"][0]
        for pipeline in (True,False):
            with ExitStack() as stack:
                paths = SimpleNamespace(workers=[Radio(),Radio()],stats=Counter(),cache={})
                exec_ = Timeline(paths,[Radio(),Radio()],stack,2,pipeline)
                results = exec_.run([stream(i) for i in range(8)])
                self.assertEqual([r[0] for r in results],list(map(str,range(8))))
                self.assertGreater(exec_.stats["peak_queued"],1)
                def broken(*args):
                    raise RuntimeError("RT stopped")
                for worker in paths.workers:
                    worker.trace = broken
                with self.assertRaisesRegex(RuntimeError,"RT stopped"):
                    exec_.run([stream(0)])
                self.assertEqual(exec_.rt.qsize(),2)

    def test_priority_preserves_complete_reservations(self):
        from controller.horizon_pool import prioritized
        for count in (0,1,2,3,4,5,11,64,600,36000):
            order = list(prioritized(7,7+count))
            self.assertEqual(sorted(order),list(range(7,7+count)))
            if count>=5:
                self.assertEqual(order[:4],[7,8,9,6+count])

    def test_bounded_pipeline_and_receive_order(self):
        def stream(i):
            yield "trace",(i,["tx"],["rx"])
            values = yield "receive",[(1,"los",{"payload":str(j)}) for j in (i,i+100)]
            return [int(x["decoded_hex"]) for x in values]
        with ExitStack() as stack:
            paths = SimpleNamespace(workers=[Radio()],stats=Counter(),cache={})
            timeline = Timeline(paths,[Radio(),Radio()],stack,4,True)
            out = timeline.run([stream(i) for i in range(24)])
            self.assertEqual(out,[[i,i+100] for i in range(24)])
            self.assertLessEqual(timeline.stats["peak_queued"],3)
            self.assertEqual(timeline.stats["receive_jobs"],48)
            self.assertEqual(timeline.stats["trace_calls"],24)
            self.assertLessEqual(timeline.stats["overlap_s"],timeline.stats["busy_s"]+1e-9)

    def test_group_dependencies(self):
        plans = [dict(begin=i,end=i+1,devices=[name]) for i,name in enumerate("ABA")]
        groups = []
        def run(streams):
            groups.append(streams)
            return streams
        measure = SimpleNamespace(temporal=SimpleNamespace(run=run))
        build = lambda p: SimpleNamespace(run=lambda:p["begin"])
        self.assertEqual(execute(plans,build,measure,0,3),[0,1,2])
        self.assertEqual(groups,[[0,1],[2]])
        plans[1]["begin"] = 0
        with self.assertRaises(ValueError):
            execute(plans,build,measure,0,3)

    def test_distribute_entire_hour_without_duplicates(self):
        from controller.horizon_pool import spread
        indices = list(spread(0,36000))
        self.assertEqual(indices[:3],[0,35999,18000])
        self.assertEqual(sorted(indices),list(range(36000)))
        self.assertEqual(list(spread(2,2)),[])
        self.assertEqual(list(spread(17,18)),[17])
        self.assertEqual(sorted(spread(7,20)),list(range(7,20)))

    def test_distant_windows_really_overlap(self):
        from threading import Barrier
        from controller.horizon_pool import Pool
        gate = Barrier(2,timeout=5)
        class Tracer:
            def trace(self,t,tx,rx):
                gate.wait()
                return t
        with ExitStack() as stack:
            paths = SimpleNamespace(workers=[Tracer(),Tracer()],stats=Counter())
            timeline = Timeline(paths,[Radio()],stack)
            active = set()
            done = {}
            def stream(t):
                return (yield "trace",(t,["a"],["b"]))
            def finish(k,value):
                done[k] = value
                active.remove(k)
            def windows():
                for k in (0,35999):
                    active.add(k)
                    yield [SimpleNamespace(k=k,cache={},stream=stream(k*10**8),
                                           finish=lambda value,k=k:finish(k,value))]
            Pool(timeline,lambda:None).run(windows(),active)
            self.assertEqual(done,{0:0,35999:3599900000000})
            self.assertEqual(timeline.stats["trace_cross_window"],1)
            self.assertEqual(timeline.stats["trace_max_gap"],35999)

    def test_reject_corrupt_staging_and_changed_jobs(self):
        import sqlite3
        from contextlib import closing
        from storage.horizon import Work, create, verify
        def emitter(t):
            return (yield "trace",(t,["a"],["b"]))
        with closing(sqlite3.connect(":memory:")) as db:
            create(db)
            work = Work(db)
            work.plan(2,iter([[{"id":"a"}],[{"id":"b"}]]),lambda:None)
            stats = Counter()
            source = work.replay(0,0,emitter(7),stats)
            next(source)
            with self.assertRaises(StopIteration):
                source.send({("a","b"):[1,2,3]})
            work.flush()
            verify(db,2,0)
            with self.assertRaisesRegex(ValueError,"Inconsistent radio checkpoint"):
                next(work.replay(0,0,emitter(8),stats))
            work.complete(1,work.tasks(1)[1],[])
            work.flush()
            verify(db,2,0)
            db.execute("UPDATE horizon_plan SET result_hash='invalid' WHERE k=1")
            with self.assertRaisesRegex(ValueError,"Damaged staged"):
                verify(db,2,0)
            db.execute("UPDATE horizon_plan SET checksum='invalid' WHERE k=0")
            with self.assertRaisesRegex(ValueError,"Damaged fixed schedule"):
                verify(db,2,0)
