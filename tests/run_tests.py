"""Run from the repository root with Python 3.12. No external engines by default."""

from pathlib import Path
import json
import math
import os
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from controller.session import Physics
from controller.connection import connection
from common.protocol import boundary

ENGINES = "--engines" in sys.argv
if ENGINES:
    sys.argv.remove("--engines")
os.environ["MT_TEST_ENGINES"] = "1" if ENGINES else "0"
from test_platform import Warehouse, Experiments
from test_beta import Beta
from test_run_controls import RunControls
from test_stability import Stability
from test_dwm import Dwm
from test_rt import RadioJournal
from test_fidelity import Fidelity
from test_study import Study
from test_tx_clock import EventClock
from test_batch import Batch
from test_temporal import TimeParallel
from test_system import SiteSystem
from test_interactive import Interactive
from test_hardening import Hardening
from test_distribution import Distribution
from test_certificates import Certificates


def example():
    return json.loads((ROOT / "docs/uwb.scenario.json").read_text(encoding="utf8"))


class Worker(unittest.TestCase):
    def motion(self, engine):
        with connection(engine) as sock:
            worker = Physics(sock, "check", "sim", example(), engine, "m31")
            errors = []
            try:
                for k in range(120):
                    worker.interval = k, boundary(k, 60), boundary(k+1, 60)
                    rows = worker.step({})["poses"]
                    if k == 0:
                        duplicate = worker.rpc.call("advance", worker.interval, {"ticks":1, "commands":[]})
                        self.assertEqual(duplicate["poses"], rows)
                    for row in rows:
                        t = row["tick"] / 60
                        expected = [-3 + 3*t, 0, .75] if row["body_id"] == "forklift" else [0, 2-.5*t, .9]
                        errors.extend(abs(x-y) for x, y in zip(expected, row["p_m"]))
                    worker.commit()
                    if k == 0:
                        worker.commit()
                print(engine, "base", worker.base, "max_error_m", max(errors), flush=True)
                self.assertLessEqual(max(errors), .002)
            finally:
                worker.close()

    def test_linear(self):
        self.motion("linear")

    @unittest.skipUnless(ENGINES, "use --engines")
    def test_isaac(self):
        self.motion("isaac")


class Ranging(unittest.TestCase):
    @unittest.skipUnless(ENGINES, "use --engines")
    def test_matlab(self):
        from radio.ranging import ranging
        with ranging("matlab", "ideal") as measure:
            for target, point in [(5., [3., 4., 0.]), (5.99584916, [5.99584916, 0., 0.])]:
                row = measure([0., 0., 0.], point, 31)
                print("ideal", row, flush=True)
                self.assertAlmostEqual(target, row[0], delta=1e-6)
                if target != 5.:
                    self.assertAlmostEqual(20., row[4], delta=1e-6)
        for model in ("los", "nlos"):
            with ranging("matlab", model) as measure:
                row = measure([0., 0., 0.], [3., 4., 0.], 31)
                print(model, row, flush=True)
                self.assertEqual(row[2], 262144)
                self.assertGreater(row[3], 0)
                self.assertTrue(math.isfinite(row[0]))


class Loop(unittest.TestCase):
    def compare(self, extra):
        from main import arguments, execute
        fixed, adaptive = execute(arguments(["--compare", *extra]), keep=True)
        self.assertEqual(fixed[0]["grants"], list(range(0, 120, 6)))
        self.assertNotEqual(fixed[0]["grants"], adaptive[0]["grants"])
        for summary, history, _ in [fixed, adaptive]:
            self.assertEqual([r["step_id"] for r in history], list(range(120)))
            self.assertEqual(summary["delivered"] + summary["pending_reports"], len(summary["grants"]))
            requests, arrivals, seen = {}, {}, set()
            self.assertEqual(history[0]["outputs"]["risk.risks"][0]["level"], "unknown")
            for k, row in enumerate(history):
                out = row["outputs"]
                for obs in row["delivered"]["estimate.observations"]:
                    oid = obs["obs_id"]
                    self.assertIn(oid, arrivals)
                    self.assertNotIn(oid, seen)
                    seen.add(oid)
                    self.assertLessEqual(arrivals[oid], row["t0_ns"])
                    self.assertNotIn("poses", obs)
                for obs in out["radio.observations"]:
                    self.assertLessEqual(obs["measured_ns"], obs["completed_ns"])
                    self.assertLessEqual(obs["completed_ns"], obs["available_ns"])
                    arrivals[obs["obs_id"]] = obs["available_ns"]
                for req in out["policy.requests"]:
                    requests[req["request_id"]] = k
                for g in out["allocate.grants"]:
                    if k:
                        self.assertEqual(requests[g["request_id"]], k-1)
                    else:
                        self.assertEqual(g["request_id"], "bootstrap")
        grants = adaptive[0]["grants"]
        self.assertIn(2, [b-a for a,b in zip(grants, grants[1:])])
        self.assertIn(9, [b-a for a,b in zip(grants, grants[1:])])

    def test_reference(self):
        self.compare([])

    @unittest.skipUnless(ENGINES, "use --engines")
    def test_real(self):
        self.compare(["--physics", "isaac", "--radio", "matlab", "--channel", "ideal"])

    @unittest.skipUnless(ENGINES, "use --engines")
    def test_industrial_early(self):
        self.compare(["--physics", "isaac", "--radio", "matlab", "--channel", "los",
                      "--receiver", "early"])

    def test_no_observations(self):
        from main import execute, arguments
        summary, history, _ = execute(arguments(["--simulate", "--drop-every", "1"]), keep=True)[0]
        self.assertEqual(summary["grants"], list(range(0,120,9)))
        self.assertTrue(all(r["outputs"]["risk.risks"][0]["level"] == "unknown" for r in history))

    def test_delay_loss(self):
        from main import execute, arguments
        args = arguments(["--simulate", "--policy", "fixed", "--drop-every", "2", "--delay-ms", "40"])
        summary, history, _ = execute(args, keep=True)[0]
        self.assertEqual((summary["lost"], summary["delivered"]), (10, 10))
        self.assertEqual([r["step_id"] for r in history if r["delivered"]["estimate.observations"]],
                         list(range(3, 120, 12)))
        self.assertTrue(all(not r["outputs"]["estimate.states"] for r in history[:3]))


class Core(unittest.TestCase):
    def test_clock(self):
        self.assertEqual([boundary(i, 60) for i in (0,1,2,3,60,120)],
                         [0,16666666,33333333,50000000,1000000000,2000000000])

    def test_wiring(self):
        from radio.profile import compile_profile
        cfg = example()
        self.assertEqual(compile_profile(cfg)[0],
                         ["estimate","risk","policy","allocate","world","radio","score"])
        for source in ("world.poses", "radio.resources"):
            cfg["nodes"]["estimate"]["inputs"]["observations"]["from"] = source
            with self.assertRaises(ValueError):
                compile_profile(cfg)
        cfg = example()
        del cfg["nodes"]["policy"]["inputs"]["resources"]
        with self.assertRaises(ValueError):
            compile_profile(cfg)

    def test_generic(self):
        from core.engine import compile_graph, run, Signature
        from common.protocol import check
        sig = Signature("decide", {"i":"count.v1"}, {"o":"count.v1"})
        src = Signature("decide", {}, {"o":"count.v1"})
        cfg = dict(format="mt.scenario.v1", seed=31,
                   clock=dict(physics_hz=60, ticks_per_window=1, windows=3),
                   executors={"a":{"mode":"inline"}}, nodes={})
        for name, provider, inputs in [
            ("second","inc", {"i":dict(delivery="now", **{"from":"first.o"})}),
            ("first","source", {})]:
            cfg["nodes"][name] = dict(service=provider, executor="a", phase="decide",
                                      inputs=inputs, outputs={"o":"count.v1"})
        schemas = {"count.v1":("now", lambda x: check(type(x) is int, "int"))}
        def compile_it(private=frozenset()):
            return compile_graph(cfg, {"inc":sig, "source":src}, schemas, private)

        class Counter:
            def on_boundary(self, ctx):
                self.k = ctx["step_id"]

            def step(self, inputs):
                return {"o":inputs.get("i", self.k)+1}

        plan = compile_it()
        for _ in range(2):
            rows = []
            run(cfg, plan, schemas, {"first":Counter(), "second":Counter()}, "sample", rows.append)
            self.assertEqual([r["outputs"]["second.o"] for r in rows], [2,3,4])
        with self.assertRaisesRegex(ValueError, "Private"):
            compile_it({"count.v1"})
        cfg["nodes"]["second"]["inputs"]["i"]["from"] = "second.o"
        with self.assertRaisesRegex(ValueError, "cycle"):
            compile_it()

    def test_commit_failure(self):
        from core.engine import run
        from radio.profile import compile_profile, Allocator, Radio, Evaluation, SCHEMAS
        from worker.physics import Motion

        class Failed:
            def step(self, inputs):
                return {"poses": Motion({"physics_hz":60}).advance(1)["poses"]}

            def commit(self):
                raise ConnectionError("lost")

        rows, cfg = [], example()
        services = dict(world=Failed(), allocate=Allocator(cfg["initial"]["allocate.grants"]),
                        radio=Radio(cfg, fixture_reading, 0, 0), score=Evaluation())
        with self.assertRaisesRegex(ConnectionError, "lost"):
            run(cfg, compile_profile(cfg), SCHEMAS, services, "reset", rows.append)
        self.assertFalse(rows)

    def test_late_duplicate(self):
        from common.protocol import Client, frame, answer, encode
        import struct
        from unittest.mock import Mock
        req = frame("run","sim","advance",(0,0,10),dict(ticks=1,commands=[]))
        result = encode(answer(req, "result", {"end_tick":1}))
        ack = encode(frame("run","sim","committed",(0,0,10)))
        sock = Mock()
        header = struct.pack("!I",len(result))
        sock.recv.side_effect = [TimeoutError(), header[:2], header[2:], result,
                                 header, result, struct.pack("!I",len(ack)), ack, b""]
        client = Client(sock,"run","sim")
        client.call("advance", (0,0,10), req["payload"])
        self.assertEqual(sock.sendall.call_args_list[0], sock.sendall.call_args_list[1])
        self.assertEqual(client.retries, 1)
        self.assertEqual(client.call("commit",(0,0,10)), {})
        with self.assertRaises(ConnectionError):
            client.call("close")

    def test_conflict(self):
        from common.protocol import Session, frame
        from worker.physics import Motion
        session = Session(Motion)
        session.handle(frame("run","sim","open",payload=dict(physics_hz=60,ticks_per_window=1,
                                                             manifest_id="a")))
        msg = frame("run","sim","advance",(0,0,16666666),dict(ticks=1,commands=[]))
        session.handle(msg)
        msg["payload"]["ticks"] = 2
        with self.assertRaises(ValueError):
            session.handle(msg)
        self.assertEqual(session.k,0)
        self.assertEqual(session.engine.tick,1)



def fixture_reading(a,b,seed,*args):
    # Scripted near and far reports for protocol tests only, independent of poses.
    return (1.25 if seed % 12 < 6 else 8.25),250040,0,0,0.


if __name__ == "__main__":
    if ENGINES:
        unittest.main(verbosity=2)
    else:
        from contextlib import nullcontext
        from unittest.mock import patch
        def fixture(*args):
            return nullcontext(fixture_reading)
        with patch("main.ranging",fixture), patch("controller.experiment.ranging",fixture):
            unittest.main(verbosity=2)
