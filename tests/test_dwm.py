"""DWM3001CDK profile, worked examples and optional MATLAB/Isaac checks."""
from collections import Counter
import json
import math
import os
from pathlib import Path
import unittest
from unittest.mock import Mock

from main import arguments
from evaluation.benchmark import bern
from radio.device import AIR_NS, configure, diagnostics
from network.energy import Ledger
from radio.propagation import link, reflection
from controller.experiment import DEFAULT, settings, experiment
from radio.ranging import ranging

DWM = DEFAULT.with_name("dwm3001cdk.json")
ENGINES = os.environ.get("MT_TEST_ENGINES")=="1"


class Dwm(unittest.TestCase):
    def test_gpu_selection(self):
        from controller.experiment import launch
        self.assertFalse(arguments(["--warehouse",str(DWM)]).uwb_gpu)
        self.assertTrue(arguments(["--warehouse",str(DWM),"--uwb-gpu"]).uwb_gpu)
        batch = arguments(["--warehouse",str(DWM),"--uwb-gpu-batch"])
        self.assertTrue(batch.uwb_gpu and batch.uwb_gpu_batch)
        with self.assertRaisesRegex(ValueError,"DWM3001CDK"):
            launch(arguments(["--warehouse",str(DEFAULT),"--uwb-gpu","--plan-only"]))

    @unittest.skipUnless(os.environ.get("MT_TEST_GPU")=="1","set MT_TEST_GPU=1 on a MATLAB GPU host")
    def test_gpu_receiver(self):
        import time
        opts = dict(settings(DWM)["radio_profile"],paths=[],direct=1.,payload_seed=11,
                    block_seed=31,noise_seed=27,snr_db=24,mode="ray")
        cases = [{},dict(inject_bad_crc=True),dict(direct=0.),dict(direct=0.,paths=[
            dict(length_m=7.8,gain=.55)]),dict(paths=[dict(length_m=8.,gain=.9,phase_rad=-1.8)])]
        jobs = [(5.,"los",dict(opts,channel_number=ch)|change)
                for ch in (5,9) for change in cases]
        results = []
        for gpu,batch in ((False,False),(True,False),(True,True)):
            with ranging("matlab","auto","adaptive",1,gpu,batch) as measure:
                self.assertEqual(bool(measure.runtime.get("gpu_batch")),batch)
                self.assertEqual(bool(measure.runtime.get("gpu_fft")),gpu)
                measure.packets(jobs)
                measure.cache_clear()
                start = time.perf_counter()
                results.append(measure.packets(jobs))
                print("GPU FFT",gpu,"matrix",batch,"warm batch seconds",time.perf_counter()-start)
                if batch:
                    # Each channel has five inputs including a missing signal.
                    self.assertEqual(measure.calls["gpu_batches"],2)
                    self.assertEqual(measure.calls["gpu_columns"],8)
                self.assertEqual(measure.cache_info().misses,len(jobs))
        self.assertEqual([p["status"] for p in results[0][:3]],["ok","crc","no_signal"])
        for candidate in results[1:]:
            for cpu,gpu in zip(results[0],candidate,strict=True):
                self.assertEqual(cpu.keys(),gpu.keys())
                for key,value in cpu.items():
                    if key in {"tof_ns","first_ns","training_nmse","score","cir_i","cir_q"}:
                        pairs = zip(value,gpu[key],strict=True) if isinstance(value,list) else [(value,gpu[key])]
                        for x,y in pairs:
                            self.assertTrue(math.isclose(x,y,abs_tol=1e-8,rel_tol=1e-10),(key,x,y))
                    else:
                        self.assertEqual(value,gpu[key],key)
        self.assertTrue(all("gpu_fft" not in opts for _,_,opts in jobs))

    def test_material_calibration(self):
        from radio.calibration import fit
        import io
        cfg = settings(DWM)
        csv = ("run,sample,split,board,channel,kind,material,reference_dbm,test_dbm,incidence_deg\n"
               "A,1,calibration,DWM3001CDK,5,obstruction,worker,-50,-58,\n"
               "B,1,holdout,DWM3001CDK,5,obstruction,worker,-50,-59,\n"
               "A,2,calibration,DWM3001CDK,5,reflection,floor,-50,-68,0\n"
               "B,2,holdout,DWM3001CDK,5,reflection,floor,-50,-69,0\n")
        f = Mock()
        f.open.return_value = io.StringIO(csv)
        r = fit(f,cfg)
        self.assertEqual(r["obstruction_db"]["worker"],8)
        self.assertEqual(r["report"]["obstruction/worker"]["before_mae_db"],3)
        self.assertAlmostEqual(r["report"]["reflection/floor"]["after_mae_db"],1)
        f.open.return_value = io.StringIO(csv.replace("B,1","A,3"))
        with self.assertRaises(ValueError):
            fit(f,cfg)

    def test_worker_close(self):
        from controller.session import Physics
        w = Mock()
        Physics.finish_session(w,ConnectionError,ConnectionError("offline"),None)
        w.close.assert_not_called()
        w.close.side_effect = OSError("offline")
        with self.assertRaises(OSError):
            Physics.finish_session(w,None,None,None)

    def test_profile(self):
        cfg = settings(DWM)
        self.assertEqual(AIR_NS,math.ceil(267136e9/1.9968e9))
        self.assertEqual(cfg["energy"]["tx_ma"],40)
        cfg["device"]["channel"] = 9
        configure(cfg)
        self.assertEqual(cfg["energy"]["rx_ma"],45)
        self.assertEqual(cfg["propagation"]["carrier_hz"],7987200000)
        cfg["device"]["channel"] = 7
        with self.assertRaises(ValueError):
            configure(cfg)

    def test_materials(self):
        dielectric = dict(epsilon_r=4.,conductivity_s_m=0.,roughness_mm=0.)
        self.assertAlmostEqual(reflection(dielectric,1,6489600000).real,-1/3,delta=1e-8)
        self.assertGreater(abs(reflection(dielectric,.1,6489600000)),1/3)
        cfg = settings(DWM)
        rf = dict(cfg["propagation"],planes=[],shadow_db=0)
        hidden,p = link([0,0,0],[3,0,0],{"worker2":[1,-1,-1,2,1,1]},rf,0,("a","b"),0)
        self.assertEqual(hidden,["worker2"])
        self.assertAlmostEqual(p["loss_db"],6.,delta=1e-6)

    def test_energy(self):
        cfg = settings(DWM)
        cfg["mac"]["board_ma"] = 1.
        totals = Counter()
        ledger = Ledger(cfg,["a","b"],0,2000000)
        ledger.packets(["a","b"],[dict(tx_ns=1000000,arrival_ns=1000020,air_ns=AIR_NS)],True)
        a,b = ledger.finish(totals).values()
        self.assertEqual(b["durations_ns"]["rx"],AIR_NS+4020)
        self.assertEqual(a["durations_ns"]["timeout"],420000)
        self.assertAlmostEqual(a["board_mj"],.006,delta=1e-8)
        spent = (40000*6+AIR_NS*40+420000*40+40000*18+(1500000-AIR_NS)*.00085)*3e-9
        self.assertAlmostEqual(totals["a"],spent+.006,delta=1e-8)
        for row in (a,b):
            self.assertEqual(sum(row["durations_ns"].values()),2000000)

    def test_metrics(self):
        d = diagnostics(Counter(packets=5,packet_ok=3,bits=1024,bit_errors=2,decoded_packets=4))
        self.assertEqual(d["ber"],2/1024)
        self.assertAlmostEqual(d["per"],.4)
        self.assertIsNone(diagnostics(Counter())["ber"])

    def test_disjoint(self):
        sample = {"Agents":[1,2,3,4],"True Positions of Agents":{
            str(i):dict(x=i*100,y=0,z=0) for i in range(1,5)},
            "Iterations":[{"ID":1,"Ranging samples between Agents":{
                "1-3":{"10":[2.1/.299702547]},"2-4":{"10":[2.3/.299702547]},
                "1-2":{"10":[400]},"4-2":{"10":None}}}]}
        f = Mock()
        f.read_bytes.return_value = json.dumps(sample).encode()
        r = bern(f)
        self.assertAlmostEqual(r["bias_m"],.1)
        self.assertAlmostEqual(r["holdout_corrected"]["mae_m"],.2)
        self.assertEqual(r["counts"]["holdout_empty"],1)

    def test_total_budget(self):
        cfg = settings(DEFAULT)
        cfg.update(seconds=2,run_attempt_budget=2)
        s = experiment(cfg,arguments(["--warehouse"]))
        for r in s["runs"].values():
            self.assertEqual(r["attempts"],2)
        self.assertEqual(s["performance"]["transport"],"local")

    @unittest.skipUnless(ENGINES,"use --engines")
    def test_receivers(self):
        with ranging("matlab","auto","adaptive") as m:
            opts = dict(settings(DWM)["radio_profile"],channel_number=5,paths=[],direct=1.,
                        payload_seed=11,block_seed=31,noise_seed=27,snr_db=24,mode="ray")
            for ch in (5,9):
                times = set()
                for mode in ("peak","lms","mmse","rake"):
                    p = m.packet(5.,"los",dict(opts,channel_number=ch,equalizer=mode))
                    self.assertEqual((p["status"],p["bit_errors"],p["air_ns"]),("ok",0,AIR_NS))
                    self.assertLess(abs(p["tof_ns"]-5/.299792458),1e9/1.9968e9)
                    times.add(p["first_ns"])
                self.assertEqual(len(times),1)
            for change,status in [({"direct":0.},"no_signal"),({"inject_bad_crc":True},"crc")]:
                r = m.packet(5.,"los",opts|change)
                self.assertEqual(r["status"],status)
                self.assertNotIn("tof_ns",r)
            multi = m.packet(5.,"los",dict(opts,paths=[dict(length_m=8.,gain=.55)]))
            self.assertGreaterEqual(len(multi["cir_ns"]),2)
            first = m.packet(5.,"los",opts)
            count = m.cache_info().hits
            self.assertEqual(m.packet(5.,"los",opts),first)
            self.assertEqual(m.cache_info().hits,count+1)
            m.cache_clear()
            self.assertEqual(m.packet(5.,"los",opts),first)
            jammer = dict(seed=23,offset_ns=0,distance_m=5.,relative_db=0.,direct=1.,paths=[])
            jam = m.packet(5.,"los",dict(opts,interferers=[jammer]))
            self.assertNotEqual(jam["status"],"ok")
            stronger = dict(jammer,relative_db=30.)
            self.assertEqual(m.packet(5.,"los",dict(opts,interferers=[stronger]))["status"],"foreign")

    @unittest.skipUnless(ENGINES,"use --engines")
    def test_closed_loop(self):
        cfg = settings(DWM)
        cfg.update(seconds=1,start_s=32)
        s = experiment(cfg,arguments(["--warehouse","--physics","isaac","--radio","matlab",
                                      "--channel","auto","--receiver","adaptive"]))
        self.assertGreater(s["performance"]["packet_cache"]["hits"],0)
        for r in s["runs"].values():
            self.assertGreater(r["ok"],0)
            self.assertEqual(r["offered_ns"],r["phy"]["packets"]*AIR_NS)
