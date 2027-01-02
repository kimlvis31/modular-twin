"""Regression checks for operational controls, independent of installed engines."""
from contextlib import closing, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from controller.connection import reap
from controller.monitor import Monitor, footprint
from main import arguments
from radio.ranging import _wait


class RunControls(unittest.TestCase):
    def test_storage_options(self):
        with redirect_stderr(StringIO()):
            for flags in (["--audit-run"], ["--journal-limit-mib","0"],
                          ["--reserve-mib","-1"], ["--run-log","bad.db"],
                          ["--run-log","same.jsonl","--trace","same.jsonl"]):
                with self.subTest(flags=flags), self.assertRaises(SystemExit):
                    prefix = ["--warehouse"] if flags==["--audit-run"] else ["--warehouse","--journal","a.sqlite"]
                    arguments(prefix+flags)

    def test_bound_shutdown(self):
        proc = Mock()
        proc.wait.side_effect = [subprocess.TimeoutExpired("child",1),
                                 subprocess.TimeoutExpired("child",1),0]
        reap(proc)
        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()

    def test_matlab_timeout_is_not_a_transport_retry(self):
        future = Mock()
        future.result.side_effect = TimeoutError()
        with self.assertRaisesRegex(RuntimeError, "MATLAB"):
            _wait(future, 5, "startup")
        future.cancel.assert_called_once()

    @unittest.skipUnless(os.getenv("MT_TEST_DIR"),"provide scratch folder")
    def test_log_budget_and_cancel(self):
        path = Path(os.environ["MT_TEST_DIR"])/(uuid4().hex+".sqlite")
        log = path.with_suffix(".jsonl")
        args = arguments(["--warehouse","--journal",str(path),"--run-log",str(log),
                          "--journal-limit-mib","1"])
        path.write_bytes(bytes(100))
        Path(str(path)+"-shm").write_bytes(bytes(100))
        with patch("controller.monitor.gpu",return_value=[]):
            with self.assertRaisesRegex(RuntimeError,"cancelled"), Monitor(args) as m:
                m.update("record",total=10,rate_hz=10,computed=3,committed=2)
                m.guard(force=True)
                Path(str(path)+"-wal").write_bytes(bytes(2**20-200))
                self.assertEqual(sum(footprint(path).values()),2**20)
                with self.assertRaises(OSError):
                    m.guard(force=True)
                raise RuntimeError("Simulation cancelled")
        last = json.loads(log.read_text().splitlines()[-1])
        self.assertEqual((last["phase"],last["computed"],last["simulation_s"]),("cancelled",3,.2))
        with self.assertRaises(FileExistsError), Monitor(args):
            self.fail("Existing evidence overwritten")

    @unittest.skipUnless(os.getenv("MT_TEST_DIR"),"provide scratch folder")
    def test_audit_interruption_and_resume(self):
        from controller.experiment import launch, settings, DEFAULT
        from storage.journal import read_db, read_header, audit_journal
        folder = Path(os.environ["MT_TEST_DIR"])/uuid4().hex
        folder.mkdir()
        cfg = settings(DEFAULT)
        cfg.update(seconds=1,seeds=[31])
        settings_file = folder/"input.json"
        settings_file.write_text(json.dumps(cfg))
        journal = folder/"result.sqlite"
        flags = ["--warehouse",str(settings_file),"--journal",str(journal),"--audit-run"]
        with patch("storage.journal.audit_journal",side_effect=ValueError("Interrupted audit")):
            with self.assertRaisesRegex(ValueError,"Interrupted audit"):
                launch(arguments(flags))
        with closing(read_db(journal)) as db:
            self.assertIsNone(read_header(db)[1])
        count = audit_journal(journal)["steps"]
        result = launch(arguments(flags+["--resume"]))
        self.assertEqual(count,result["steps"])
        self.assertEqual(count,result["resumed_at"])
        self.assertEqual(audit_journal(journal)["decisions_sha256"],result["decisions_sha256"])

    @unittest.skipUnless(os.getenv("QT_QPA_PLATFORM")=="offscreen","needs headless Qt")
    def test_link_identity_across_reports(self):
        from types import SimpleNamespace
        from PySide6.QtWidgets import QApplication, QComboBox
        from viewer.hour_view import HourViewer
        app = QApplication.instance() or QApplication([])
        state = SimpleNamespace(condition=QComboBox(),pair=QComboBox(),reading_key=None,
                                rate=10,begin=0,duration=.3,partial=False,pair_keys=(),
                                link_label=str,sensors=Mock(),perceived=Mock(detail=""))
        state.condition.addItem("Fixed","fixed")
        a = dict(pair=["a","x"],range_m=1.,risk="low")
        b = dict(pair=["b","x"],range_m=None,risk="unknown")
        state.run = dict(frames=[dict(results={"fixed":dict(decisions=lst)})
                                 for lst in ([],[a,b],[b,a])])
        for t in (0,.1,.2,0):
            state.t = t
            HourViewer.show_readings(state)
            if t==.1:
                state.pair.setCurrentIndex(1)
                HourViewer.show_readings(state)
            if t:
                self.assertIs(state.perceived.present.call_args.args[0],b)
                self.assertEqual(state.pair.currentText(),"b ↔ x")
            else:
                self.assertEqual(state.pair.count(),0)
                self.assertIsNone(state.perceived.present.call_args.args[0])
        app.processEvents()

    def test_recorded_asset_identity(self):
        from viewer.hour_remote import ROOT, recording, scene_files
        from environments.warehouse.usd_assets import hashes
        folder = ROOT/"outputs/a3_base"
        if not (folder/"provenance.json").is_file():
            self.skipTest("requires saved A03 schedule")
        assets = hashes("A03")
        hello = recording(folder, assets)
        self.assertIn("library/Worker",scene_files(folder,hello))
        wrong = dict(assets, **{"library/Worker.usda":"0"*64})
        with self.assertRaisesRegex(ValueError,"do not match"):
            scene_files(folder,recording(folder,wrong))

    def test_legacy_worker_is_only_a_visual_compatibility_rule(self):
        from viewer.hour_remote import ROOT, recording
        folder = ROOT/"outputs/a3_base"
        if not (folder/"provenance.json").is_file():
            self.skipTest("requires A03 base motion")
        old = "44b736978d8c8d42bfd972de8d7f605022c8571497053b6a8280372129f20d4f"
        actual = recording(folder, {"library/Worker.usda":old})
        self.assertEqual(actual["hashes"]["library/Worker"],old)
        self.assertEqual(actual["hashes"]["clip"],recording(folder)["hashes"]["clip"])
