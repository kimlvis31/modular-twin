"""Clock oracles for granted packet events. No GPU, data files or MATLAB required."""
from contextlib import ExitStack
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from controller.experiment import DEFAULT, settings
from network.medium import Network
from network.packets import transmit
from network.pipeline import resolve
from radio.device import AIR_NS
from radio.event_rt import channel, module


class Radio:
    batch_slots = True

    def __init__(self):
        self.tracer = self
        self.times = []
        self.decode = []
        self.absent = False
        self.fail = None

    def trace(self,t,tx,rx):
        self.times.append((t,tx,rx))
        rays = [] if self.absent else [(30.25e-9,0.,.001,[["specular","wall",[1,2,3]]],0,0,0,0,0)]
        return {(a,b):([0,0,1],[3,0,1],channel(rays)) for a in tx for b in rx}

    def packet(self,d,mode,opts):
        self.decode.append(opts)
        return dict(status="crc" if len(self.decode)==self.fail else "ok",
                    air_ns=AIR_NS,tof_ns=8.5)


class EventClock(unittest.TestCase):
    def setUp(self):
        cfg = settings(DEFAULT.with_name("dwm3001cdk.json"))
        cfg["radio_profile"].update(clock_ppm=[0,0],jitter_ns=0)
        cfg.update(rt_events={"seed":31},delay_ms=150)
        cfg["mac"]["parallel_limit"] = 1
        self.radio = Radio()
        self.a,self.b = "forklift2_a3","worker7"
        actors = {self.a:[0,0,1],self.b:[3,0,1]}
        self.world = SimpleNamespace(start_s=328,at=lambda t:(actors,{}))
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.net = Network(cfg,resolve(cfg["modules"],cfg["graph"]),"fixed",31,
                           dict(tracks=actors),stack,self.radio,"auto")

    def step(self,k):
        context = dict(run_id="test",step_id=k,t0_ns=k*10**8,t1_ns=(k+1)*10**8)
        with patch.object(self.net,"prepare_slots",side_effect=AssertionError("speculation")):
            return self.net.step(context,self.world)

    def test_ideal_retains_timing_and_skips_drop(self):
        self.net.cfg.update(reception_model="ideal",loss=1,occluded_loss=1,retries=2)
        result = self.step(0)["attempts"]
        self.assertEqual(len(result),1)
        self.assertTrue(result[0]["measurement_valid"])
        self.assertEqual(len(self.radio.decode),3)
        self.assertTrue(all("timing_only" not in o for o in self.radio.decode))
        self.assertEqual(self.net.summary()["phy"]["per"],0)
        self.assertNotEqual(result[0]["reading_m"],3)

    def test_ideal_crc_failure_preserves_all_transmissions(self):
        self.radio.fail = 1
        self.net.cfg.update(reception_model="ideal",retries=2)
        row, = self.step(0)["attempts"]
        self.assertEqual([l["status"] for l in row["legs"]],["crc","ok","ok"])
        self.assertEqual(row["failure"],"crc")
        self.assertEqual(row["status"],"unavailable")
        self.assertNotIn("report",row)
        t = row["at_ns"]
        self.assertEqual([l["tx_ns"] for l in row["legs"]],
                         [t,t+AIR_NS+100000,t+2*AIR_NS+250000])
        self.assertEqual([l["tx"] for l in row["legs"]],[self.a,self.b,self.a])
        self.assertEqual(self.net.stats["retries"],0)

    def test_ideal_does_not_invent_a_range(self):
        self.radio.absent = True
        self.net.cfg.update(reception_model="ideal",retries=2)
        result = self.step(0)["attempts"]
        self.assertEqual(len(result),1)
        row = result[0]
        self.assertEqual(row["status"],"unavailable")
        self.assertEqual(row["failure"],"no_signal")
        self.assertEqual(len(row["legs"]),3)
        self.assertEqual(len(self.radio.times),3)
        self.assertFalse(row["measurement_valid"])
        self.assertIsNone(row["reading_m"])
        self.assertNotIn("report",row)
        self.assertEqual(self.net.summary()["retries"],0)
        self.assertFalse(self.radio.decode)

    def test_capture_uses_warehouse(self):
        from main import arguments
        opts = arguments(["--rt-capture","--site","a2_base","--output","example.sqlite"])
        self.assertEqual(opts.schedule,"a2_base")
        self.assertEqual(opts.warehouse.name,"a03_people.json")
        self.assertEqual(opts.journal.name,"example.sqlite")
        self.assertEqual(opts.seconds,1)
        self.assertEqual(opts.channel,"auto")

    def test_reply_clock(self):
        self.assertEqual([module(self.a),module(self.b)],["F2.A3","P7.T1"])
        attempt, = self.step(0)["attempts"]
        base = 328000000000
        delay = 31
        first = 1000000
        response = first+AIR_NS+delay+100000
        final = response+AIR_NS+delay+150000
        a,b = self.a,self.b
        self.assertEqual(self.radio.times,[(base+first,[a],[b]),(base+response,[b],[a]),
                                           (base+final,[a],[b])])
        self.assertEqual([o["scene_ns"] for o in self.radio.decode],[t for t,_,_ in self.radio.times])
        for leg in attempt["legs"]:
            self.assertEqual(leg["arrival_ns"],leg["tx_ns"]+delay)
            self.assertEqual(leg["rx_end_ns"],leg["arrival_ns"]+AIR_NS)
            self.assertAlmostEqual(leg["snr_db"],-14.3-60+94)
            self.assertEqual(leg["delay_ns"],8.5)
        report = attempt["report"]
        self.assertEqual(report["available_ns"],final+AIR_NS+31+150000000)
        self.assertEqual(self.step(1)["decisions"][0]["received"],[])
        self.assertEqual(self.step(2)["decisions"][0]["received"],[report["obs_id"]])

    def test_idle_and_expired(self):
        self.net.book.clear()
        self.assertEqual(self.step(0)["attempts"],[])
        self.net.book=[((self.a,self.b),"expired",0,0,100000000,1)]
        self.assertEqual(self.step(1)["attempts"],[])
        self.assertEqual(self.radio.times,[])

    def test_failed_response_and_retry(self):
        self.radio.fail = 2
        a,b = self.step(0)["attempts"]
        self.assertEqual([leg["name"] for leg in a["legs"]],["poll","response"])
        self.assertNotIn("report",a)
        self.assertEqual(b["retry"],1)
        self.assertEqual(len(self.radio.times),5)
        self.assertEqual(self.radio.times[2][0],328002000000)

    def test_no_path(self):
        self.radio.absent = True
        attempts = self.step(0)["attempts"]
        self.assertEqual(len(self.radio.times),2)
        self.assertEqual(self.radio.decode,[])
        for item in attempts:
            leg, = item["legs"]
            self.assertIsNone(leg["arrival_ns"])
            self.assertEqual(leg["status"],"no_signal")
            self.assertNotIn("report",item)

    def test_parallel_same_timestamp(self):
        active = [dict(pair=(self.a,self.b)),dict(pair=("forklift1_a2","worker9"))]
        transmit(self.net,self.world,active,777777)
        self.assertEqual(len(self.radio.times),3)
        self.assertEqual(self.radio.times[0][0],328000777777)
        for item in active:
            for leg in item["legs"]:
                other, = leg["interferers"]
                self.assertEqual(other["offset_ns"],0)
                self.assertEqual(other["rays"],[[30.25e-9,0.,.001]])
                self.assertLess(leg["sinr_db"],leg["snr_db"])
