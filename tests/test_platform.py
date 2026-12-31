"""Warehouse tests use the original local inputs read-only and leave no run files."""

import math
import os
from pathlib import Path
import unittest

from controller.session import Physics
from controller.connection import connection
from common.contracts import FRAME
from common.protocol import digest
from environments.warehouse.sources import audit, DEFAULT_DATA
from environments.warehouse.routes import center, plan, Timeline


class Warehouse(unittest.TestCase):
    def test_sources(self):
        result = audit(DEFAULT_DATA)
        self.assertEqual((result["A02"]["balance"],result["A02"]["burst"]), (12628,330))
        self.assertEqual((result["A03"]["pairs"],result["A03"]["simultaneous"]), (8401,2))
        self.assertEqual(result["A05"], dict(candidates=7257,matched=953,lines=20650,
                                            wave33187=24, unique_locations=22, missing=0))

    def test_routes(self):
        scene = plan(DEFAULT_DATA)
        self.assertEqual(center((61,31)), [34.65,.55])
        self.assertEqual(center((33,30)), [33.55,31.35])
        self.assertEqual(center((0,15)), [17.05,67.65])
        first,last = scene["events"]
        self.assertEqual([first["dock"],last["dock"],last["requested_s"]], [6,21,1740])
        self.assertGreaterEqual(last["picked_s"],1740)
        tl = Timeline(scene)
        self.assertEqual([tl.cargo(t)["1"][0] for t in
            (0,first["picked_s"], first["dropped_s"], last["picked_s"], last["dropped_s"])],
            ["waiting","forklift1","stored","forklift1","shipped"])
        for n in (1,2,4,8):
            batch = plan(DEFAULT_DATA,n,"hour",2)
            self.assertEqual(len(batch["events"]),66)
            self.assertEqual(len(set(e["source_index"] for e in batch["events"])),66)
            owners, stored = {}, {}
            for e in batch["events"]:
                self.assertGreaterEqual(e["start_s"], max(owners.get(e["truck"],0),e["requested_s"]))
                owners[e["truck"]] = e["returned_s"]
                if e["leg"]=="in":
                    stored[e["cargo"]] = e["dropped_s"]
                else:
                    self.assertGreaterEqual(e["picked_s"], stored[e["cargo"]])
            seen = set()
            for key, track in batch["tracks"].items():
                if not key.startswith("forklift"):
                    continue
                for a,b in zip(track,track[1:]):
                    if b[0]-a[0] > 1:
                        self.assertEqual(a[1:],b[1:])
                        continue
                    occupied = {(a[0],*a[1:]),(a[0],*b[1:])}
                    self.assertTrue(occupied.isdisjoint(seen))
                    seen.update(occupied)

    @unittest.skipUnless(os.environ.get("MT_TEST_ENGINES")=="1", "use --engines")
    def test_scene(self):
        scene = plan(DEFAULT_DATA,2,"hour",2)
        cfg = dict(clock=dict(physics_hz=60,ticks_per_window=6),seed=31,frame=FRAME,
                   profile=dict(scene_id="a03",fleet=2,people=2,jobs="hour",start_s=28,view=False))
        errors = []
        with connection("isaac") as sock:
            worker = Physics(sock,"checkScene","sim",cfg,"isaac","m"+digest(cfg),scene)
            try:
                for k in range(20):
                    worker.interval = k,k*100000000,(k+1)*100000000
                    for row in worker.step({})["poses"]:
                        p,q = Timeline(scene).at(row["body_id"],28+row["tick"]/60)
                        errors.append(math.dist(row["p_m"],p))
                    worker.commit()
            finally:
                worker.close()
        print("A03 120 ticks / four actors max replay delta",max(errors))
        self.assertLessEqual(max(errors),.002)

class Experiments(unittest.TestCase):
    def test_obstacles_and_power(self):
        from network.medium import blocked, occupied
        from network.energy import energy
        from common.contracts import antenna
        q = math.sqrt(.5)
        p = antenna({"p_m":[1,2,0],"q_wxyz":[q,0,0,q]},[1,0,1])
        self.assertAlmostEqual(math.dist(p,[5,3,1]),4.)
        self.assertTrue(blocked(p,[5,3,1],[2,2,0,3,4,2]))
        self.assertFalse(blocked(p,[5,3,1],[2,4,0,3,5,2]))
        self.assertAlmostEqual(energy(3,10,10**9),30.,places=8)
        self.assertEqual(occupied([dict(slot=x) for x in [0,0,1]]),[True,True,False])

    def test_validation(self):
        from unittest.mock import mock_open, patch
        from controller.experiment import validate_links
        csv = "run,attempt,split,truth_m,observed_m,simulated_m\n" + (
            "x,1,holdout,5,8,5\nx,2,holdout,6,2,6\nx,3,holdout,1,,1\n")
        with patch("controller.experiment.fingerprint",return_value="sample"):
            with patch.object(Path,"open",mock_open(read_data=csv)):
                r = validate_links(Path("unused.csv"))
                self.assertAlmostEqual(r["observed_rate"],2/3)
                self.assertAlmostEqual(r["observed_vs_truth"]["mae_m"],3.5)
                self.assertAlmostEqual(r["observed_vs_truth"]["rmse_m"],math.sqrt(12.5))
            with patch.object(Path,"open",mock_open(read_data=csv+"x,4,calibration,1,1,1\n")):
                with self.assertRaisesRegex(ValueError,"leakage"):
                    validate_links(Path("unused.csv"))

    def test_dashboard_and_trace(self):
        import io, json
        from unittest.mock import patch
        from main import arguments
        from controller.experiment import settings, DEFAULT, experiment
        from viewer import studio
        captured = []
        def record(path,data):
            captured.append(data)
        cfg = settings(DEFAULT)
        cfg.update(seconds=1)
        args = arguments(["--warehouse","--dashboard","unused.html"])
        trace = io.BytesIO()
        with patch.object(studio,"export",record):
            summary = experiment(cfg,args,trace)
        rows = [json.loads(r) for r in trace.getvalue().splitlines()]
        self.assertEqual(rows[0]["kind"],"open")
        self.assertEqual(rows[-1],dict(kind="close",**summary))
        self.assertEqual([x["step_id"] for x in rows[1:-1]],list(range(10)))
        self.assertEqual(captured[0]["summary"],summary)
        self.assertEqual(len(captured[0]["frames"]),10)
        # The HTML embeds JSON, so tuples in memory become arrays in both outputs.
        frames = json.loads(json.dumps(captured[0]["frames"]))
        for frame, step in zip(frames,rows[1:-1],strict=True):
            self.assertEqual(frame["results"],step["results"])
            self.assertEqual(frame["k"],step["step_id"])
            self.assertNotIn("jpeg",frame)

    def test_camera_arguments(self):
        import io
        from contextlib import redirect_stderr
        from main import arguments
        for missing in (["--warehouse"], ["--physics","isaac"], ["--dashboard","unused.html"]):
            flags = ["--warehouse","--physics","isaac","--dashboard","unused.html","--camera"]
            for arg in missing:
                flags.remove(arg)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                arguments(flags)

    @unittest.skipUnless(os.environ.get("MT_TEST_ENGINES")=="1", "use --engines")
    def test_warehouse_camera(self):
        import base64, io
        from unittest.mock import patch
        from main import arguments
        from controller.experiment import settings, DEFAULT, experiment
        cfg = settings(DEFAULT)
        cfg.update(seconds=1)
        flags = ["--warehouse","--physics","isaac","--dashboard","unused.html"]
        trace = io.BytesIO()
        with patch("viewer.studio.export") as export:
            baseline = experiment(cfg,arguments(flags))
            camera = experiment(cfg,arguments(flags+["--camera"]),trace)
        for key in ("path_sha256","decisions_sha256","runs"):
            self.assertEqual(baseline[key],camera[key])
        frames = export.call_args.args[1]["frames"]
        self.assertEqual(len(frames),10)
        self.assertNotIn(b'"jpeg"',trace.getvalue())
        for k, frame in enumerate(frames):
            self.assertEqual({p["tick"] for p in frame["poses"]},{k*6})
            image = base64.b64decode(frame["jpeg"],validate=True)
            self.assertTrue(image.startswith(b"\xff\xd8") and image.endswith(b"\xff\xd9"))
        self.assertNotEqual(frames[0]["jpeg"],frames[-1]["jpeg"])
        from viewer.desktop import QApplication, Viewer
        app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
        viewer = Viewer(export.call_args.args[1])
        try:
            viewer.slider.setValue(4)
            values = [m.text() for m in viewer.metrics]
            viewer.render.click()
            self.assertEqual(viewer.viewport.image.width(),1280)
            self.assertEqual(viewer.viewport.image.height(),720)
            self.assertEqual(viewer.viewport.image_key,4)
            self.assertEqual([m.text() for m in viewer.metrics],values)
            viewer.slider.setValue(8)
            self.assertEqual(viewer.viewport.image_key,8)
            viewer.flat.click()
            self.assertIsNone(viewer.viewport.image)
            self.assertEqual(viewer.slider.value(),8)
            viewer.whole.click()
            self.assertFalse(viewer.render.isEnabled())
        finally:
            viewer.close()
            app.processEvents()

    def test_ports(self):
        from network.pipeline import resolve
        with self.assertRaises(ValueError):
            resolve(dict(estimate="p2",risk="p1",policy="p3"))
        with self.assertRaises(ValueError):
            resolve(dict(estimate="absent",risk="p2",policy="p3"))

    def test_repeat(self):
        from main import arguments
        from controller.experiment import settings, DEFAULT, experiment
        cfg = settings(DEFAULT)
        cfg.update(fleet=2,people=2,jobs="hour",seconds=3,slots=2,seeds=[31,55])
        args = arguments(["--warehouse"])
        a,b = [experiment(cfg,args) for _ in range(2)]
        for key in ("path_sha256","decisions_sha256","runs"):
            self.assertEqual(a[key],b[key])
        self.assertEqual(len(a["runs"]),4)
        self.assertGreater(sum(x["collision"] for x in a["runs"].values()),0)
        self.assertGreater(sum(x["rejected"] for x in a["runs"].values()),0)
        # A final-slot collision cannot retry. Four slots give the same population a later opportunity.
        cfg["slots"] = 4
        more = experiment(cfg,args)
        self.assertEqual(more["path_sha256"],a["path_sha256"])
        self.assertGreater(sum(x["retries"] for x in more["runs"].values()),0)
        cfg["retries"] = 0
        off = experiment(cfg,args)
        self.assertEqual(sum(x["retries"] for x in off["runs"].values()),0)
        for r in a["runs"].values():
            self.assertEqual(r["ok"],r["delivered"]+r["pending_reports"])
            self.assertGreaterEqual(r["offered_ns"],r["occupied_ns"])
        print("Multi-pair",a["path_sha256"],a["decisions_sha256"],a["runs"]["31/fixed"])

    @unittest.skipUnless(os.environ.get("MT_TEST_ENGINES")=="1", "use --engines")
    def test_warehouse_engines(self):
        from main import arguments
        from controller.experiment import settings, DEFAULT, experiment
        cfg = settings(DEFAULT)
        cfg.update(seconds=2, screens=[[10.,1.,0.,60.,56.,3.]], occluded_loss=0.)
        cfg.update(policies=["fixed"])
        result = experiment(cfg,arguments(["--warehouse","--physics","isaac","--radio","matlab",
                                           "--channel","auto"]))
        run = result["runs"]["31/fixed"]
        self.assertEqual(run["attempts"],4)
        self.assertEqual(run["blocked"],4)
        self.assertEqual(run["delivered"],4)
        print("Real warehouse industrial",result["run_id"],run)
