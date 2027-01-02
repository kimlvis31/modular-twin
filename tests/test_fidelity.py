import base64
from contextlib import redirect_stderr
import io
from types import SimpleNamespace
import unittest

from main import arguments
from evaluation.physical import commands,sizes
from radio.fidelity import settings
from radio.event_rt import Tracer
from hardware.engine import reception


class Fidelity(unittest.TestCase):
    def test_scope(self):
        flags = ["--batch","physical","--input","a.db","--output","b.db"]
        self.assertEqual(arguments(flags).fidelity,"baseline")
        for extra in (["--iq-events","1:2"],["--fidelity","detailed","--brake-ticks","30"],
                      ["--cargo-material","wood"]):
            with redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                arguments(flags+extra)
        args = arguments(flags+["--fidelity","detailed","--cargo-material","plywood","--iq-events","1:2"])
        cfg = settings({"seconds":1},args)
        self.assertEqual(cfg["cargo_material"],"plywood")
        self.assertEqual(cfg["iq_ns"],[1,2])
        for span in ("0:0","1:0","-1:1","0:100000001","1000000000:1000000001","1:2:3"):
            with self.assertRaises(ValueError):
                settings({"seconds":1},SimpleNamespace(iq_events=span))

    def test_iq_selection(self):
        cfg = dict(mac=dict(tx_dbm=-10,noise_dbm=-95),hardware={},radio_profile={},
                   device=dict(channel=5),fidelity=dict(iq_ns=[10,20]))
        for t,expected in ((9,False),(10,True),(19,True),(20,False)):
            leg = dict(scene_ns=t+10**9,tx_ns=t,tx="a",rx="b",tx_id="x",payload="00",
                       address=0,channel="los",distance_m=1,propagation=dict(first_ns=3.,loss_db=55.,paths=[]),
                       payload_seed=1,block_seed=2,noise_seed=3,jitter_seed=4)
            self.assertEqual(reception(cfg,1,leg,[])[2]["capture_iq"],expected)
        self.assertEqual(sizes(dict.fromkeys(("rx","tx","filter"),base64.b64encode(bytes(32))))["rx"],2)
        with self.assertRaises(ValueError):
            sizes(dict(rx="YQ=="))

    def test_rt_mounts_and_empty_bands(self):
        request = dict(scene_ns=99)
        data = dict(solve_ns=[3,4],request=request,positions={"F1.A1":[0,0,0],"P1.T1":[2,0,0]},
                    frequencies_hz=[1.,2.],paths=[[[],[[1e-8,1.,0.,[],0,0,0,0,2.]]]],
                    mounts={"F1.A1":{"yaw_rad":1.},"P1.T1":{"yaw_rad":2.}})
        triple, = Tracer(None).decode(request,data,["forklift1_a1"],["worker1"]).values()
        self.assertEqual(triple[2]["mounts"],list(data["mounts"].values()))
        self.assertEqual(triple[2]["paths"][0]["band"],1)
        self.assertEqual(triple[2]["paths"][0]["doppler_hz"],2.)
        self.assertAlmostEqual(triple[2]["loss_db"],3.01029995664)

    def test_brake_response(self):
        def command(t,brake):
            return dict(body="forklift1",effective_ns=t,brake=brake)
        active,history = {},[]
        for i,(brake,following,x) in enumerate(((False,True,0),(True,False,1),(False,False,2))):
            rows = [dict(body_id="forklift1",speed_scale=s,p_m=[p,0,0],time_ns=i*2+j,held=False)
                    for j,(s,p) in enumerate(((1,x),(.5,x+.5),(0,x+.5)))]
            commands(dict(actuation=dict(applied=[command(i*2,brake)],issued=[command(i*2+2,following)]),
                          poses=rows,t1_ns=i*2+2),active,history)
        self.assertFalse(active)
        item, = history
        self.assertEqual([item[k] for k in ("issued_ns","applied_ns","ramp_start_ns",
                         "route_stopped_ns","released_ns","moving_again_ns")],[2,2,3,4,4,5])
        self.assertEqual(item["travel_m"],.5)
