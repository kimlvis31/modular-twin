"""Batch-mode acceptance without MATLAB, CUDA or private recordings."""
from collections import Counter
from contextlib import ExitStack, nullcontext, closing, redirect_stderr
import io
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from controller import batch
from controller.experiment import launch
from environments.warehouse.sources import PROJECT
from main import arguments
from network.packets import drive
from storage.journal import audit_journal, at, read_db
from storage.physical import export, load, state
from test_tx_clock import Radio


class Batch(TestCase):
    @skipUnless(os.environ.get("MT_TEST_DIR") and (PROJECT/"outputs/a3_base/schedule.json").exists(),
                "requires base schedule and scratch folder")
    def test_live_finalize_after_disconnect(self):
        from storage.journal import Journal, read_header
        journal = Path(os.environ["MT_TEST_DIR"])/(uuid4().hex+".sqlite")
        flags = ["--warehouse","scenarios/warehouse/a03_people.json","--schedule","a3_base",
                 "--interactive","--physics","linear","--seconds","1","--journal",str(journal)]
        radio = Radio()
        radio.runtime,radio.profile = {},Counter()
        def receiver(*args):
            return nullcontext(SimpleNamespace(runtime={},packets=lambda jobs:[radio.packet(*j) for j in jobs]))
        with patch("controller.experiment.ranging",side_effect=receiver), \
             patch("controller.batch.open_tracer",side_effect=lambda *a:nullcontext(radio)):
            with patch.object(Journal,"finish",side_effect=ConnectionError("cut")):
                with self.assertRaisesRegex(ConnectionError,"cut"):
                    launch(arguments(flags))
            with closing(read_db(journal)) as db:
                head,end = read_header(db)
                self.assertIsNone(end)
            flags.append("--resume")
            with self.assertRaisesRegex(ValueError,"manifest mismatch"):
                launch(arguments(flags+["--actuation","observe"]))
            count = len(radio.times)
            final = launch(arguments(flags))
            self.assertEqual(len(radio.times),count)
            self.assertEqual(final["run_id"],head["run_id"])
            self.assertEqual(final["resumed_at"],final["steps"])
            self.assertEqual(audit_journal(journal)["steps"],final["steps"])
            with self.assertRaisesRegex(ValueError,"already completed"):
                launch(arguments(flags))

    def test_frequency_models(self):
        from radio.device import frequency_plan
        from radio.event_rt import channel, spectral_channel, ray_rows
        fc = 6489600000
        self.assertEqual(frequency_plan(5,fc+1)["frequencies_hz"],[fc])
        self.assertEqual(frequency_plan(5,fc+1,"carrier")["frequencies_hz"],[fc+1])
        centers = frequency_plan(5,fc,"subband",5)["frequencies_hz"]
        self.assertEqual(centers,[6289920000,6389760000,6489600000,6589440000,6689280000])
        self.assertEqual(frequency_plan(9,7987200000,"subband",2)["frequencies_hz"],
                         [7862400000,8112000000])
        rows = [(1e-8,1.,0.,[],0,0,0,0,0)]
        self.assertEqual(spectral_channel([rows],[fc]),channel(rows))
        combined = spectral_channel([rows]*5,centers)
        self.assertAlmostEqual(combined["loss_db"],0.)
        self.assertEqual([r[3:] for r in ray_rows(combined)],[[j,5] for j in range(5)])
        partial = spectral_channel([[],rows],[1,2])
        self.assertAlmostEqual(partial["loss_db"],3.0102999566)
        self.assertEqual(ray_rows(partial)[0][3:],[1,2])
        self.assertIsNone(spectral_channel([[],[]],[1,2])["first_ns"])
        with redirect_stderr(io.StringIO()):
            flags = ["--rt-capture","--output","out.db"]
            for extra in (["--subbands","2"],["--frequency-model","carrier","--subbands","2"],
                          ["--frequency-model","subband","--subbands","0"],
                          ["--frequency-model","subband","--subbands","2049"]):
                with self.assertRaises(SystemExit):
                    arguments(flags+extra)
            with self.assertRaises(SystemExit):
                arguments(["--batch","sensors","--input","in.db","--output","out.db",
                           "--frequency-model","carrier"])

    def test_rt_effects(self):
        from itertools import product
        from radio.rt_options import DEFAULTS, selected, normalized
        keys = ("diffuse","transmission","diffraction")
        for values in product((False,True),repeat=3):
            expected = dict(zip(keys,values))
            flags = ["--rt-"+key for key in keys if expected[key]]
            for base in (["--rt-capture"],["--batch","physical","--input","in.db"]):
                opts = arguments([*base,"--output","out.db",*flags])
                self.assertEqual(selected(opts),DEFAULTS | expected)
        self.assertEqual(normalized({"diffraction":False}),DEFAULTS)
        self.assertEqual(normalized({"rays":20000})["max_paths"],20000)
        base = ["--rt-capture","--output","out.db"]
        opts = arguments(base+["--rt-depth","0","--rt-rays","20000","--rt-seed","0"])
        self.assertEqual(selected(opts),DEFAULTS | dict(depth=0,rays=20000,seed=0))
        with redirect_stderr(io.StringIO()):
            for flags in (["--rt-depth","-1"],["--rt-seed","-1"],["--rt-max-paths","0"],
                          ["--rt-rays","0"],["--rt-edge-diffraction"],["--no-rt-diffraction-lit-region"]):
                with self.assertRaises(SystemExit):
                    arguments(base+flags)
            for flags in (["--no-rt-los"],["--rt-depth","2"],["--rt-deterministic"],["--rt-seed","0"]):
                with self.assertRaises(SystemExit):
                    arguments(["--batch","sensors","--input","a.db","--output","b.db",*flags])
        with redirect_stderr(io.StringIO()):
            for key in keys:
                with self.assertRaises(SystemExit):
                    arguments(["--rt-"+key])
                with self.assertRaises(SystemExit):
                    arguments(["--batch","sensors","--input","in.db","--output","out.db","--rt-"+key])

    def test_options(self):
        with redirect_stderr(io.StringIO()):
            for flags in (["--seconds","1"],["--rt-diffraction"],["--uwb-gpu"]):
                with self.assertRaises(SystemExit):
                    arguments(["--batch","sensors","--input","one.db","--output","two.db"]+flags)
        self.assertEqual(arguments(["--batch","physical","--input","one.db","--output","two.db"]).channel,"auto")

    def test_firmware_options(self):
        flags = ["--input","a.sqlite","--output","b.sqlite"]
        physical = ["--batch","physical",*flags]
        self.assertEqual(arguments(physical+["--firmware","beacon"]).firmware,"beacon")
        self.assertEqual(arguments(physical+["--time-parallel"]).rt_workers,2)
        with redirect_stderr(io.StringIO()):
            for invalid in (["--batch","sensors",*flags,"--firmware","beacon"],
                            physical+["--reception-model","ideal"],physical+["--baud","0"],
                            physical+["--time-parallel","--predict-grants"]):
                with self.assertRaises(SystemExit):
                    arguments(invalid)

    @skipUnless(os.environ.get("MT_TEST_DIR") and os.environ.get("QT_QPA_PLATFORM")=="offscreen",
                "Provide an offscreen display and a test directory")
    def test_reception_form(self):
        try:
            from PySide6.QtWidgets import QApplication
            from viewer.simulate import Simulation
        except ImportError:
            self.skipTest("Requires PySide6")
        if not (PROJECT/"outputs/a3_base/schedule.json").is_file():
            self.skipTest("A03 base assets required")
        app = QApplication.instance() or QApplication([])
        panel = Simulation(Path(os.environ["MT_TEST_DIR"]))
        self.addCleanup(panel.close)
        panel.scenario.setCurrentText("a3_base")
        panel.show()
        app.processEvents()
        self.assertTrue(panel.programs["host"].isVisible())
        self.assertTrue(panel.frequency_model.isVisible())
        self.assertTrue(panel.fidelity.isVisible())
        panel.fidelity.setCurrentIndex(panel.fidelity.findData("detailed"))
        physical = ["--warehouse",panel.scenario.currentData(),"--sensing","fixed"]
        panel.physical_args(physical)
        self.assertEqual(arguments(physical).fidelity,"detailed")
        self.assertTrue(panel.iq_events.isVisible())
        self.assertFalse(panel.brake_ticks.isVisible())
        panel.mode.setCurrentIndex(panel.mode.findData("interactive"))
        panel.iq_events.setText("1000000:1000001")
        panel.brake_ticks.setValue(6)
        panel.cargo_material.setCurrentText("plywood")
        self.assertTrue(panel.brake_ticks.isVisible())
        flags = ["--warehouse",panel.scenario.currentData(),"--journal","unused.sqlite"]
        panel.physical_args(flags)
        options = arguments(flags)
        self.assertEqual((options.iq_events,options.brake_ticks,options.cargo_material),
                         ("1000000:1000001",6,"plywood"))
        panel.mode.setCurrentIndex(0)
        panel.fidelity.setCurrentIndex(0)
        self.assertFalse(panel.iq_events.isVisible())
        self.assertTrue(panel.effects_box.isVisible())
        from radio.rt_options import DEFAULTS, selected
        for key,box in panel.rt_effects.items():
            self.assertEqual(box.isChecked(),DEFAULTS[key])
        self.assertFalse(panel.rt_effects["edge_diffraction"].isEnabled())
        for key in ("diffuse","transmission","diffraction"):
            box = panel.rt_effects[key]
            box.click()
            flags = ["--warehouse",panel.scenario.currentData(),"--sensing","fixed"]
            panel.physical_args(flags)
            self.assertEqual([x for x in flags if x.startswith("--rt-") and x!="--rt-workers"],["--rt-"+key])
            box.click()
        for box in panel.rt_effects.values():
            box.setChecked(True)
        self.assertTrue(panel.rt_effects["edge_diffraction"].isEnabled())
        panel.rt_effects["los"].click()
        panel.rt_effects["specular"].click()
        panel.rt_effects["diffraction_lit_region"].click()
        numbers = dict(depth=3,rays=25000,max_paths=4000,seed=0)
        for key,value in numbers.items():
            panel.rt_numbers[key].setValue(value)
        self.assertEqual(panel.frequency_model.currentData(),"center")
        self.assertFalse(panel.subbands.isVisible())
        for mode in ("subband","carrier","center"):
            panel.frequency_model.setCurrentIndex(panel.frequency_model.findData(mode))
            panel.subbands.setValue(4)
            app.processEvents()
            self.assertEqual(panel.subbands.isVisible(),mode=="subband")
            args = ["--warehouse",panel.scenario.currentData(),"--sensing","fixed"]
            panel.physical_args(args)
            parsed = arguments(args)
            self.assertEqual(parsed.frequency_model,mode)
            self.assertEqual(parsed.subbands,4 if mode=="subband" else None)
        self.assertEqual(panel.programs["host"].currentData(),"ds_twr")
        self.assertEqual(panel.sensing.currentData(),"fixed")
        panel.mode.setCurrentIndex(panel.mode.findData("interactive"))
        panel.target = lambda:SimpleNamespace(remote=True,host="lab")
        app.processEvents()
        self.assertTrue(panel.actuation.isVisible())
        self.assertFalse(panel.parallel.isVisible())
        self.assertFalse(panel.engines.isVisible())
        panel.concurrent_radio.click()
        app.processEvents()
        self.assertTrue(panel.engines.isVisible() and panel.rt_workers.isVisible())
        self.assertFalse(panel.pipeline.isVisible())
        flags = ["--warehouse",panel.scenario.currentData(),"--sensing","fixed","--journal","live.sqlite"]
        panel.physical_args(flags)
        panel.path = Path("live.sqlite")
        with patch.object(panel.process,"start") as start:
            panel.start_run(flags)
            start.assert_called_once()
        panel.busy(False)
        live = arguments(flags)
        self.assertEqual(live.reconnect,1)
        self.assertTrue(live.concurrent_radio and live.pipeline)
        self.assertEqual(live.matlab_batch_size,1)
        self.assertTrue(panel.receive_size.isVisible())
        panel.receive_size.setCurrentIndex(panel.receive_size.findData(4))
        self.assertFalse(live.time_parallel)
        self.assertTrue(panel.resume_run.isEnabled())
        self.assertTrue(live.interactive)
        self.assertEqual(selected(live),dict(los=False,specular=False,diffraction=True,diffuse=True,
            transmission=True,deterministic=True,edge_diffraction=True,diffraction_lit_region=False,**numbers))
        panel.rt_effects["diffraction"].click()
        self.assertFalse(panel.rt_effects["diffraction_lit_region"].isEnabled())
        no_diff = []
        panel.physical_args(no_diff)
        self.assertFalse(any("diffraction" in item for item in no_diff))
        self.assertEqual((live.physics,live.worker_target,live.firmware),("isaac","lab","ds_twr"))
        panel.mode.setCurrentIndex(0)
        box = panel.programs["host"]
        box.setCurrentIndex(box.findData("beacon"))
        panel.baud.setValue(115200)
        self.assertEqual(panel.scope.text(),"Full horizon")
        panel.parallel.setCurrentIndex(panel.parallel.findData("parallel"))
        flags = ["--warehouse",panel.scenario.currentData(),"--sensing","fixed"]
        panel.physical_args(flags)
        self.assertTrue(arguments(flags).require_horizon)
        self.assertEqual(arguments(flags).matlab_batch_size,4)
        panel.parallel.setCurrentIndex(panel.parallel.findData("window"))
        self.assertEqual(panel.scope.text(),"Within each control window")
        flags = ["--warehouse",panel.scenario.currentData(),"--sensing","fixed"]
        panel.physical_args(flags)
        self.assertTrue(arguments(flags).window_parallel)
        for i in range(2):
            panel.parallel.setCurrentIndex(i)
            args = ["--warehouse",panel.scenario.currentData(),"--sensing","fixed"]
            panel.physical_args(args)
            result = arguments(args)
            self.assertEqual(result.firmware,"beacon")
            self.assertEqual(result.baud,115200)
            self.assertEqual(result.serial,i==1)
            self.assertEqual(result.time_parallel,i==0)
            self.assertEqual(panel.rt_workers.isVisible(),i==0)
            self.assertEqual(panel.receive_size.isVisible(),i==0)
            self.assertEqual(panel.pipeline.isVisible(),i==0)
        panel.sensing.setCurrentIndex(0)
        self.assertFalse(panel.parallel.isVisible())

    def test_motion(self):
        source = dict(duration_s=2,tracks={"F1":[[0,0,2,330,0],[1,4,2,390,1],[2,4,2,390,1]]},
                      people={},load_tracks={})
        pose = state(source,250000000)["actors"]["F1"]
        self.assertEqual(pose["pose"],[1,2,345,.25])
        self.assertEqual(pose["velocity"],[4,0,60,1])
        self.assertEqual(state(source,10**9)["actors"]["F1"]["velocity"],[0]*4)
        with self.assertRaises(ValueError):
            state(source,-1)
        with self.assertRaises(ValueError):
            batch.RecordedMotion(None,0,6).advance({},{"stop":True})

    def test_condition_order_and_failure(self):
        calls = []
        def exchange(name):
            result = yield "receive",[name]
            if result[0]:
                yield "receive",[name+"-reply"]
            return name
        def packets(jobs):
            calls.append(jobs)
            return [x!="a" for x in jobs]
        self.assertEqual(drive([exchange("a"),exchange("b")],SimpleNamespace(packets=packets)),["a","b"])
        self.assertEqual(calls,[["a","b"],["b-reply"]])

    def test_exact_keys_and_window_eviction(self):
        radio = Radio()
        paths = batch.Paths.__new__(batch.Paths)
        paths.workers,paths.stats,paths.cache = [radio],Counter(),{}
        paths.serial,paths.source = False,None
        first = (16,["a"],["b"])
        paths.many([first,first,(17,["a"],["b"]),(16,["b"],["a"])])
        self.assertEqual(len(radio.times),3)
        paths.begin(1)
        paths.many([first])
        self.assertEqual(len(radio.times),4)

    @skipUnless(os.environ.get("MT_TEST_DIR") and (PROJECT/"outputs/a3_base/schedule.json").exists(),
                "requires base schedule and scratch folder")
    def test_batch_round_trip(self):
        root = Path(os.environ["MT_TEST_DIR"])/uuid4().hex
        motion,run,sensors,other = [root.with_suffix("."+x+".sqlite") for x in ("physical","radio","sensors","other")]
        info = export("a3_base",motion)
        self.assertEqual(load(motion)[0],info)
        def physical(target,*extra):
            return arguments(["--batch","physical","--input",str(motion),"--output",str(target),
                              "--start-s","328","--seconds","1",*extra])
        radio = Radio()
        radio.runtime = {}
        radio.profile = Counter()
        fake = SimpleNamespace(runtime={},packets=lambda jobs:[radio.packet(*j) for j in jobs])
        def receiver(*args):
            return nullcontext(fake)
        with patch("controller.experiment.ranging",side_effect=receiver), \
             patch("controller.batch.open_tracer",side_effect=lambda *a:nullcontext(radio)):
            original = launch(physical(run))
            self.assertEqual(original["firmware"]["host"],"ds_twr")
            self.assertEqual(original["frequency_plan"]["model"],"center")
            from radio.rt_options import DEFAULTS
            for key,value in DEFAULTS.items():
                self.assertEqual(original["rt_events"][key],value)
            for flags in (["--rt-diffuse"],["--rt-transmission"],["--rt-diffraction"],
                          ["--rt-depth","1"],["--rt-max-paths","1234"],["--rt-rays","2345"],
                          ["--no-rt-los"],["--no-rt-specular"],["--rt-seed","0"],["--rt-deterministic"]):
                with self.assertRaisesRegex(ValueError,"incompatible"):
                    launch(physical(other,*flags,"--reuse-channels",str(run)))
            with self.assertRaisesRegex(ValueError,"incompatible"):
                launch(physical(other,"--frequency-model","subband","--subbands","2",
                                "--reuse-channels",str(run)))
            traces = len(radio.times)
            self.assertGreater(traces,0)
            with closing(read_db(run)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM propagation_paths").fetchone()[0],traces)
                self.assertEqual(db.execute("SELECT count(*) FROM tx_events").fetchone()[0],traces)
                self.assertGreater(db.execute("SELECT count(*) FROM server_events").fetchone()[0],0)
            radio.times.clear()
            cached = launch(physical(other,"--reuse-channels",str(run),"--async-storage"))
            self.assertEqual(audit_journal(other)["steps"],10)
            self.assertEqual(cached["decisions_sha256"],original["decisions_sha256"])
            self.assertFalse(radio.times)
            with closing(sqlite3.connect(other)) as db:
                db.execute("DELETE FROM radio_events WHERE kind='tx'")
                db.commit()
            with self.assertRaisesRegex(ValueError,"Radio event index mismatch"):
                audit_journal(other)
            # A stopped time executor must not journal speculative windows.
            from collections import namedtuple
            fake.profile,fake.calls = Counter(),Counter()
            fake.cache_info = lambda:namedtuple("Info","hits misses")(0,0)
            for size in (1,4,8):
                grouped = root.with_suffix(f".group{size}.sqlite")
                result = launch(physical(grouped,"--time-parallel","--reuse-channels",str(run),
                                         "--matlab-engines","4","--matlab-batch-size",str(size)))
                self.assertEqual(result["decisions_sha256"],original["decisions_sha256"])
                self.assertEqual(result["runs"],original["runs"])
                self.assertEqual(result["performance"]["rt"]["reused"],traces)
                self.assertEqual(result["performance"]["temporal"]["matlab_batch_size"],size)
            timeline = root.with_suffix(".time.sqlite")
            def temporal():
                return physical(timeline,"--time-parallel","--reuse-channels",str(run),
                                "--matlab-engines","4","--matlab-batch-size","4")
            def cancelled():
                if not timeline.exists():
                    return False
                with closing(read_db(timeline)) as connection:
                    if not connection.execute("SELECT 1 FROM sqlite_master WHERE name='steps'").fetchone():
                        return False
                    return connection.execute("SELECT count(*) FROM steps").fetchone()[0]>=4
            partial = temporal()
            partial.cancelled = cancelled
            with self.assertRaisesRegex(RuntimeError,"cancelled"):
                launch(partial)
            self.assertEqual(audit_journal(timeline)["steps"],4)
            resumed = temporal()
            resumed.resume = True
            mismatch = temporal()
            mismatch.resume = True
            mismatch.matlab_batch_size = 2
            with self.assertRaisesRegex(ValueError,"Resume manifest mismatch"):
                launch(mismatch)
            mismatch.firmware = "beacon"
            mismatch.matlab_engines = 2
            mismatch.matlab_batch_size = None
            with self.assertRaisesRegex(ValueError,"Resume manifest mismatch"):
                launch(mismatch)
            continued = launch(resumed)
            self.assertEqual(continued["resumed_at"],4)
            self.assertEqual(continued["decisions_sha256"],original["decisions_sha256"])
            self.assertEqual(audit_journal(timeline)["steps"],10)
            self.assertFalse(radio.times)
            del fake.temporal
            with self.assertRaisesRegex(ValueError,"incompatible"):
                launch(physical(sensors,"--reuse-channels",str(run),"--dwm-channel","9"))
        def replay():
            return arguments(["--batch","sensors","--input",str(run),"--output",str(sensors)])
        with patch("controller.experiment.ranging",side_effect=AssertionError("engine launched")), \
             patch("controller.batch.open_tracer",side_effect=AssertionError("RT launched")):
            interrupted = replay()
            def stop_after_three():
                if not sensors.exists():
                    return False
                with closing(read_db(sensors)) as connection:
                    return connection.execute("SELECT count(*) FROM steps").fetchone()[0]>=3
            interrupted.cancelled = stop_after_three
            with self.assertRaisesRegex(RuntimeError,"cancelled"):
                launch(interrupted)
            resumed = replay()
            resumed.resume = True
            resumed.async_storage = True
            recording = launch(resumed)
            self.assertEqual(recording["resumed_at"],3)
        self.assertEqual(recording["path_sha256"],original["path_sha256"])
        self.assertIsNone(recording["performance"]["packet_calls"])
        after = recording["runs"]["31/fixed"]
        self.assertTrue(after["recorded_radio"])
        for field in ("tx_events","crc_checked","crc_passed","serial_frames","wifi_packets","energy_mj"):
            self.assertEqual(after[field],original["runs"]["31/fixed"][field])
        self.assertEqual(audit_journal(sensors)["steps"],10)
        with closing(read_db(run)) as a, closing(read_db(sensors)) as b:
            for k in range(10):
                self.assertEqual(at(a,k)["results"]["31/fixed"]["decisions"],
                                 at(b,k)["results"]["31/fixed"]["decisions"])
        with closing(sqlite3.connect(motion)) as db, db:
            db.execute("UPDATE physical SET checksum='broken'")
        with self.assertRaises(ValueError):
            load(motion)
        with closing(sqlite3.connect(run)) as db, db:
            db.execute("UPDATE run SET summary=NULL")
        with ExitStack() as stack,self.assertRaises(ValueError):
            batch.Source(run,stack)

    @skipUnless(os.environ.get("MT_TEST_DIR") and (PROJECT/"outputs/a3_base/schedule.json").exists(),
                "requires base schedule and scratch folder")
    def test_crc_rejection_never_traces_a_speculative_reply(self):
        from radio.device import AIR_NS
        radio = Radio()
        radio.runtime,radio.profile = {},Counter()
        def reject(*args):
            return dict(status="crc",crc_checked=True,crc_ok=False,decoded_hex=None,
                        air_ns=AIR_NS,tof_ns=8.5)
        radio.packet = reject
        journal = Path(os.environ["MT_TEST_DIR"])/(uuid4().hex+".sqlite")
        opts = arguments(["--warehouse","scenarios/warehouse/a03_people.json","--schedule","a3_base",
                          "--start-s","328","--seconds","1","--journal",str(journal),
                          "--rt-deterministic","--require-horizon"])
        with patch("controller.experiment.ranging",return_value=nullcontext(
                SimpleNamespace(runtime={},packets=radio.packets))), patch(
                "controller.batch.open_tracer",return_value=nullcontext(radio)):
            row = launch(opts)["runs"]["31/fixed"]
        self.assertEqual((row["tx_events"],row["crc_checked"],row["crc_passed"]),(32,32,0))
        self.assertEqual(sorted(t for t,_,_ in radio.times),
                         [328000000000+k*100000000+i*1000000
                          for k in (0,3,6,9) for i in range(1,9)])

    @skipUnless(os.environ.get("MT_TEST_DIR") and (PROJECT/"outputs/a3_base/schedule.json").exists(),
                "requires base schedule and scratch folder")
    def test_horizon_interrupted_before_server_and_adaptive_gate(self):
        from storage.horizon import Work
        from storage.journal import unpack
        root = Path(os.environ["MT_TEST_DIR"])/uuid4().hex
        radio = Radio()
        radio.runtime,radio.profile = {},Counter()
        def options(suffix,*extra):
            return arguments(["--warehouse","scenarios/warehouse/a03_people.json","--schedule","a3_base",
                              "--start-s","328","--seconds","1","--journal",str(root.with_suffix(suffix+".sqlite")),
                              "--rt-deterministic",*extra])
        def receiver(*args):
            return nullcontext(SimpleNamespace(runtime={},packets=radio.packets))
        with patch("controller.experiment.ranging",side_effect=receiver), \
             patch("controller.batch.open_tracer",side_effect=lambda *a:nullcontext(radio)):
            baseline = launch(options(".ref","--serial"))
            radio.times.clear()
            stage = options(".stage","--require-horizon")
            real = Work.complete
            def cut(work,k,key,output):
                real(work,k,key,output)
                if any(r["result"]["tx_count"] for r in output):
                    raise ConnectionError("cut after radio")
            with patch.object(Work,"complete",cut),self.assertRaisesRegex(ConnectionError,"cut after radio"):
                launch(stage)
            stage_path = stage.journal
            interrupted = audit_journal(stage_path)
            self.assertEqual(interrupted["steps"],0)
            self.assertGreater(interrupted["staged"],0)
            with closing(read_db(stage_path)) as db:
                first = db.execute("SELECT payload FROM horizon_results").fetchall()
                complete = {leg["scene_ns"] for (blob,) in first for r in unpack(blob)
                            for leg in r["result"]["legs"]}
                partial = db.execute("SELECT count(*) FROM horizon_jobs").fetchone()[0]
            self.assertTrue(complete)
            radio.times.clear()
            resumed = launch(options(".stage","--require-horizon","--resume"))
            self.assertTrue(complete.isdisjoint(t for t,_,_ in radio.times))
            self.assertEqual(resumed["decisions_sha256"],baseline["decisions_sha256"])
            self.assertEqual(resumed["runs"],baseline["runs"])
            perf = resumed["performance"]["temporal"]
            self.assertEqual(perf["restored_windows"],interrupted["staged"])
            self.assertEqual(perf.get("restored_trace",0)+perf.get("restored_receive",0),partial)
            with closing(read_db(stage_path)) as db:
                for table in ("horizon_results","horizon_jobs"):
                    self.assertEqual(db.execute("SELECT count(*) FROM "+table).fetchone()[0],0)
            self.assertEqual(audit_journal(stage_path)["steps"],10)
            with self.assertRaisesRegex(ValueError,"Full horizon"):
                launch(options(".reject","--require-horizon","--sensing","adaptive"))
            with self.assertRaisesRegex(ValueError,"Full horizon"):
                launch(options(".mixed","--require-horizon","--tag-firmware","beacon"))
            adaptive = launch(options(".adaptive","--sensing","adaptive","--time-parallel"))
            self.assertEqual(adaptive["performance"]["scheduling"],"window")
