"""Regression tests for warehouse phases 15–24. Disk tests use an explicit scratch directory."""
import math
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from main import arguments
from warehouse.study import DEFAULT, settings, experiment, launch
from warehouse.graph import resolve, timing
from warehouse.journal import read_db, replay
from warehouse.motion import interpolate, footprint, gap
from warehouse.propagation import bounce, link, captured
from warehouse.mac import Ledger

BETA = DEFAULT.with_name("beta.json")


class Beta(unittest.TestCase):
    def test_time_and_stale(self):
        from contextlib import ExitStack
        from warehouse.medium import Pair
        cfg = settings(BETA)
        self.assertEqual(timing(cfg)["periods"],dict(fixed=3,low=3,high=1,unknown=1))
        self.assertEqual(timing(settings(DEFAULT))["periods_exceeding_validity"],["fixed","low","unknown"])
        with ExitStack() as stack:
            p = Pair(("a","b"),resolve(cfg["modules"],cfg["graph"]),"adaptive",cfg,7,stack)
            p.inbox = [dict(pair=["a","b"],measured_ns=0,completed_ns=1,available_ns=2,
                            range_m=1.,status="ok",obs_id="r",exchange_id="x")]
            for k,t in enumerate((1,350000000,350000001)):
                result = p.decide(dict(t0_ns=t,t1_ns=t+1,step_id=k),1)
                self.assertEqual(p.stale,k==2)
                self.assertEqual(result["risks"][0]["level"],("unknown","high","unknown")[k])

    def test_wiring(self):
        cfg = settings(BETA)
        nodes = dict(reversed(list(cfg["modules"].items())))
        nodes["position"] = nodes.pop("estimate")
        import json
        graph = json.loads(json.dumps(cfg["graph"]).replace("estimate.","position."))
        self.assertEqual(list(resolve(nodes,graph)),["position","risk","policy"])
        graph["connections"]["risk.states"] = "input.observations"
        with self.assertRaises(ValueError):
            resolve(nodes,graph)
        graph["connections"].pop("risk.states")
        with self.assertRaises(ValueError):
            resolve(nodes,graph)
        from types import SimpleNamespace
        from uwb_profile import STATE, REQUEST
        loop = SimpleNamespace(metadata=dict(inputs={"x":STATE},outputs={"x":STATE,"r":REQUEST}))
        with patch("warehouse.graph.discover",return_value={"loop":loop}), self.assertRaises(ValueError):
            resolve({"a":"loop"},dict(connections={"a.x":"a.x"},outputs={"requests":"a.r"}))

    def test_motion(self):
        pts = [[0,0,0],[1,1,0],[2,1,1],[3,1,1]]
        def xy(t):
            return interpolate(pts,[0,1,2,3],t,.4)[0]
        self.assertLess(math.dist(xy(2.5),[1,1]),1e-6)
        self.assertLess(math.dist(xy(1-.0000001),xy(1+.0000001)),1e-6)
        v = [[(b-a)*100 for a,b in zip(xy(i/100),xy((i+1)/100))] for i in range(300)]
        self.assertLessEqual(max(math.hypot(*p) for p in v),1.000001)
        self.assertLess(max(math.dist(a,b)*100 for a,b in zip(v,v[1:])),2.501)
        def body(x):
            return footprint(dict(p_m=[x,0,.9],q_wxyz=[1,0,0,0],body_id="worker"))
        self.assertAlmostEqual(gap(body(0),body(1)),.48)
        self.assertLess(gap(body(0),body(.4)),0)

    def test_reflections(self):
        rf = settings(BETA)["propagation"]
        a,b = [1,1,2],[4,1,2]
        plane = rf["planes"][0]
        ray = bounce(a,b,plane)
        self.assertAlmostEqual(ray["length_m"],5.,delta=1e-6)
        self.assertLess(math.dist(ray["point_m"],[2.5,1,0]),1e-6)
        self.assertIsNone(bounce(a,b,plane,[[2,0,0,3,2,1]]))
        self.assertIsNone(bounce(a,b,dict(plane,span_m=[[0,1],[0,1]])))
        def sample(t):
            return link(a,b,{},rf,2,("a","b"),t)[1]
        self.assertAlmostEqual(sample(199999999)["shadow_db"],sample(200000000)["shadow_db"],places=6)
        self.assertEqual(sample(0)["block_seed"],sample(100000000)["block_seed"])

    def test_radio_ledger(self):
        cfg = settings(BETA)
        devices = {"a":0.,"b":0.}
        ledger = Ledger(cfg,devices,0,2000000)
        ledger.exchange(("a","b"),1000000,100000,False,550000)
        results = ledger.finish(devices)
        for row in results.values():
            self.assertEqual(sum(row["durations_ns"].values()),2000000)
        expected = 3*(.002*1370000+6*40000+30*200000+45*100000+.04*250000+8*40000)/1e9
        self.assertAlmostEqual(devices["a"],expected,delta=1e-8)
        ledger = Ledger(cfg,devices,0,2000000)
        ledger.exchange(("a","b"),1000000,100000,True,0)
        self.assertEqual(ledger.finish(devices)["a"]["durations_ns"]["timeout"],420000)
        active = [dict(pair=("a","b")),dict(pair=("c","d"))]
        points = dict(a=[0,0],b=[1,0],c=[1,1],d=[0,1])
        losses = {a["pair"]:0 for a in active}
        self.assertLess(captured(active[0],active,points,cfg["mac"],losses),6)
        points["c"],points["d"] = [100,1],[100,2]
        self.assertGreater(captured(active[0],active,points,cfg["mac"],losses),6)

    @unittest.skipUnless(os.environ.get("MT_TEST_DIR"),"choose a scratch directory")
    def test_resume(self):
        from physics import Physics
        path = Path(os.environ["MT_TEST_DIR"])/(uuid4().hex+".sqlite")
        cfg = settings(BETA)
        cfg.pop("radio_profile")
        cfg.update(seconds=2)
        args = arguments(["--warehouse","--journal",str(path)])
        reference = experiment(cfg,arguments(["--warehouse"]))
        original = Physics.step
        def interrupt(world,inputs):
            if world.interval[0]==7:
                raise ConnectionError("test disconnect")
            return original(world,inputs)
        with patch.object(Physics,"step",interrupt), self.assertRaises(ConnectionError):
            experiment(cfg,args)
        args.resume = True
        with self.assertRaisesRegex(ValueError,"manifest mismatch"):
            experiment(dict(cfg,seconds=3),args)
        result = experiment(cfg,args)
        self.assertEqual(result["resumed_at"],7)
        for key in ("path_sha256","decisions_sha256","runs"):
            self.assertEqual(result[key],reference[key])
        self.assertEqual([r["k"] for r in replay(path,6,3)["frames"]],[6,7,8])
        with self.assertRaisesRegex(ValueError,"already completed"):
            experiment(cfg,args)

    def test_render_isolation(self):
        from warehouse import studio
        cfg = settings(DEFAULT)
        cfg.update(seconds=1)
        args = arguments(["--warehouse","--record","unused.mtr"])
        args.camera=True
        with patch("warehouse.render.capture",side_effect=RuntimeError("disconnected")), \
             patch.object(studio,"save_record") as save:
            result = experiment(cfg,args)
        self.assertEqual(result["camera_error"],"disconnected")
        self.assertEqual(len(save.call_args.args[1]["frames"]),10)
        self.assertNotIn("jpeg",save.call_args.args[1]["frames"][0])

    @unittest.skipUnless(os.environ.get("MT_TEST_ENGINES")=="1","use --engines")
    def test_exchange(self):
        from ranging import ranging
        cfg = settings(BETA)
        a,b = [0.,0.,0.],[3.,4.,0.]
        profile = dict(cfg["radio_profile"],mode="ray",direct=1.,paths=[],block_seed=42,jitter_ns=0.)
        with ranging("matlab","auto","adaptive") as measure:
            ideal = measure.exchange(a,b,7,"ideal",profile)
            self.assertAlmostEqual(ideal[0],5.,delta=1e-4)
            profile["clock_ppm"] = [0.,0.]
            self.assertAlmostEqual(measure.exchange(a,b,7,"ideal",profile)[0],5.,delta=1e-6)
            profile["jitter_ns"] = .1
            first = measure.exchange(a,b,7,"los",profile)
            self.assertEqual(first,measure.exchange(a,b,7,"los",profile))
            self.assertEqual(len(set(first[5:8])),3)
            self.assertTrue(math.isfinite(measure.exchange(a,b,7,"nlos",dict(profile,mode="statistical"))[0]))

    @unittest.skipUnless(os.environ.get("MT_TEST_DIR") and os.environ.get("MT_OPENSSL"),
                         "provide scratch folder and OpenSSL path for loopback TLS")
    def test_tls_reconnect(self):
        import subprocess
        import sys
        import socket
        import json
        from physics import Physics
        temp = Path(os.environ["MT_TEST_DIR"]).resolve()/uuid4().hex
        temp.mkdir()
        def ssl(*cmd):
            subprocess.run([os.environ["MT_OPENSSL"],*cmd],cwd=temp,check=True,
                           stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
        ssl("req","-x509","-newkey","rsa:2048","-nodes","-days","1","-subj","/CN=temporary-test",
            "-addext","basicConstraints=critical,CA:TRUE","-addext","keyUsage=critical,keyCertSign,cRLSign",
            "-keyout","ca.key","-out","ca.pem")
        for host,usage in (("localhost","serverAuth"),("controller","clientAuth")):
            ssl("req","-newkey","rsa:2048","-nodes","-subj","/CN="+host,
                "-out",host+".csr","-keyout",host+".key")
            (temp/"ext").write_text("subjectAltName=DNS:"+host+"\nextendedKeyUsage="+usage+
                "\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n")
            ssl("x509","-req","-days","1","-in",host+".csr","-CA","ca.pem","-CAkey","ca.key",
                "-CAcreateserial","-extfile","ext","-out",host+".pem")
        cfg = settings(DEFAULT)
        cfg["seconds"] = 2
        cfg["seeds"] = [42,100]
        (temp/"scene.json").write_text(json.dumps(cfg))
        ref = experiment(cfg,arguments(["--warehouse"]))
        worker = DEFAULT.parents[2]/"src/physics_worker.py"
        proc = subprocess.Popen([sys.executable,"-B","-u",str(worker),"--engine","linear",
                "--listen","127.0.0.1","--port","0","--sessions","2","--ca","ca.pem",
                "--cert","localhost.pem","--key","localhost.key","--client-name","controller"],
                cwd=temp,stdout=subprocess.PIPE,text=True)
        try:
            port = int(proc.stdout.readline().strip().split()[-1])
            args = arguments(["--warehouse",str(temp/"scene.json"),"--remote","localhost",
                              "--port",str(port),"--journal",str(temp/"session.sqlite"),"--reconnect","1"])
            step = Physics.step
            cuts = []
            def drop(world,inputs):
                if world.interval[0]==6 and not cuts:
                    cuts.append(6)
                    world.rpc.sock.shutdown(socket.SHUT_RDWR)
                    raise ConnectionError("Interrupted TLS session")
                return step(world,inputs)
            env = {k:str(temp/v) for k,v in dict(MT_CA="ca.pem",MT_CERT="controller.pem",
                                                  MT_KEY="controller.key").items()}
            with patch.dict(os.environ,env),patch.object(Physics,"step",drop):
                result = launch(args)
            self.assertEqual(proc.wait(timeout=10),0)
            self.assertEqual(result["resumed_at"],6)
            self.assertGreater(result["heartbeat_count"],0)
            for key in ("path_sha256","decisions_sha256","runs"):
                self.assertEqual(ref[key],result[key])
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
            proc.stdout.close()
