"""Clock oracles for granted packet events. No GPU, data files or MATLAB required."""
from contextlib import ExitStack
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from controller.experiment import DEFAULT, settings
from hardware.deployment import Deployment
from hardware.firmware import configure
from hardware.serial import Ports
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
        ok = len(self.decode)!=self.fail
        return dict(status="ok" if ok else "crc",crc_checked=True,crc_ok=ok,
                    decoded_hex=opts["payload"] if ok else None,air_ns=AIR_NS,tof_ns=8.5)

    def packets(self,jobs):
        return [self.packet(*job) for job in jobs]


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
        self.cfg,self.stack = cfg,stack
        self.install("ds_twr")

    def install(self,name):
        configure(self.cfg,SimpleNamespace(firmware=name))
        actors = {self.a:"forklift2",self.b:"worker7"}
        scene = dict(tracks=actors,radio_scene=dict(modules={n:dict(device=b) for n,b in actors.items()}))
        self.net = Deployment(self.cfg,resolve(self.cfg["modules"],self.cfg["graph"]),"fixed",31,
                              scene,self.stack,self.radio,"auto")

    def step(self,k):
        ctx = dict(run_id="test",step_id=k,t0_ns=k*10**8,t1_ns=(k+1)*10**8)
        return self.net.step(ctx,self.world)

    def test_crc_blocks_only_firmware_continuation(self):
        for stage in range(1,5):
            self.radio = Radio()
            self.radio.fail = stage
            self.install("ds_twr")
            result = self.step(0)
            self.assertEqual(len(self.radio.times),stage)
            self.assertFalse(result["reports"])
            self.assertEqual(result["attempts"][0]["failure"],"crc")
            self.assertTrue(any(e.get("interrupt")=="rx_error" for e in result["events"]))
            self.assertEqual(self.net.summary()["crc_passed"],stage-1)

    def test_no_path(self):
        self.radio.absent = True
        result = self.step(0)
        self.assertFalse(self.radio.decode)
        self.assertEqual(len(self.radio.times),1)
        self.assertTrue(any(e.get("interrupt")=="rx_timeout" for e in result["events"]))

    def test_no_command_or_serial(self):
        self.net.ports.cfg["disconnected"] = ["forklift2"]
        row = self.step(0)
        self.assertEqual(row["serial"][0]["status"],"disconnected")
        self.assertFalse(self.radio.times)
        self.assertFalse(row["reports"])

    def test_stamps_and_server_delay(self):
        row = self.step(0)
        a, = row["attempts"]
        self.assertEqual([module(self.a),module(self.b)],["F2.A3","P7.T1"])
        self.assertEqual([x["tx"] for x in a["legs"]],[self.a,self.b]*2)
        for x,y,wait in zip(a["legs"],a["legs"][1:],[100000,150000,80000]):
            self.assertEqual(y["tx_ns"],x["arrival_ns"]+AIR_NS+wait)
        self.assertEqual(a["legs"][0]["scene_ns"],328001000000)
        self.assertEqual(a["completed_ns"],row["serial"][-1]["done_ns"])
        self.assertFalse(self.step(1)["decisions"][0]["received"])
        self.assertTrue(self.step(2)["decisions"][0]["received"])

    def test_repeated_beacon_sender_calendar(self):
        from controller.horizon import schedule
        self.install("beacon")
        windows = list(schedule(self.net,4))
        self.assertEqual([rows[0]["initial"][self.b]["sequence"] for rows in windows],[0,1,2,3])
        self.assertEqual([rows[0]["plan"]["begin"] for rows in windows],
                         [950000,100950000,200950000,300950000])
        self.assertFalse(self.radio.times)

    def test_beacon_is_not_a_range(self):
        self.install("beacon")
        row = self.step(0)
        self.assertEqual(len(self.radio.times),1)
        self.assertFalse(row["reports"])
        self.assertIn("rx_ticks",row["server_frames"][0]["data"])
        self.assertEqual(self.step(1)["consumed"],row["server_frames"])

    def test_uart(self):
        port = Ports(dict(baud=1000000,buffer=5,chunk=2))
        first = port.transfer("A","up",0,b"first")
        self.assertEqual(first["done_ns"],50000)
        self.assertEqual(port.receive(first),b"first")
        self.assertEqual(port.transfer("A","up",0,b"x")["status"],"overflow")
        self.assertEqual(port.transfer("A","down",0,b"x")["done_ns"],10000)
        self.assertEqual(port.transfer("A","up",50000,b"x")["done_ns"],60000)

    def custom(self,handlers):
        from hardware.engine import Interval
        from network.packets import drive
        cfg = self.net.cfg
        devices = {name:{} for name in handlers}
        plan = dict(begin=0,end=1000000,id="x",devices=devices)
        programs = {n:SimpleNamespace(handle=h) for n,h in handlers.items()}
        stream = Interval(cfg,31,0,plan,programs,{},{n:0 for n in handlers}).run()
        return drive([stream],self.radio)[0]

    def test_listen_at_arrival_and_one_to_many(self):
        received = {}
        def send(state,event):
            if event["kind"]=="ready":
                return [dict(op="tx",payload=bytes(range(30)),after_ns=5000)]
            return [dict(op="sleep")]
        def listener(name,delay):
            def listen(state,event):
                if event["kind"]=="ready":
                    return [dict(op="rx",after_ns=5000+delay,timeout_ns=200000)]
                received[name] = event
                return [dict(op="sleep")]
            return listen
        row = self.custom(dict(sender=send,a=listener("a",0),b=listener("b",15),c=listener("c",40)))
        self.assertEqual(row["tx_count"],1)
        self.assertEqual(len(self.radio.times),1)
        self.assertEqual(len(self.radio.decode),2)
        self.assertEqual(received["a"]["payload"],bytes(range(30)))
        self.assertEqual(set(received["b"]),{"kind","clock","timestamp","payload"})
        self.assertEqual(received["c"]["kind"],"rx_timeout")

    def test_retry_is_explicit_and_timer_can_be_cancelled(self):
        def send(state,event):
            if event["kind"]=="ready":
                return [dict(op="timer",token=9,after_ns=50000),dict(op="cancel",token=9),
                        dict(op="tx",payload=bytes(30),after_ns=5000)]
            self.assertNotEqual(event["kind"],"timer")
            if event["kind"]=="tx_complete" and not state:
                state["sent"] = True
                return [dict(op="rx",timeout_ns=20000)]
            if event["kind"]=="rx_timeout":
                return [dict(op="tx",payload=b"R"*30)]
            return [dict(op="sleep")]
        row = self.custom({"one":send})
        self.assertEqual(row["tx_count"],2)
        tx = [e for e in row["events"] if e["kind"]=="tx"]
        self.assertEqual(tx[1]["ns"]-tx[0]["ns"],AIR_NS+20000)

    def test_overlapping_packets_share_the_receiver(self):
        def source(offset):
            def send(state,event):
                if event["kind"]=="ready":
                    return [dict(op="tx",payload=bytes([offset])*30,after_ns=offset)]
                return [dict(op="sleep")]
            return send
        def listen(state,event):
            if event["kind"]=="ready":
                return [dict(op="rx",timeout_ns=300000)]
            return [dict(op="sleep")]
        row = self.custom(dict(first=source(10),second=source(30),receiver=listen))
        self.assertEqual(row["tx_count"],2)
        self.assertEqual(len(self.radio.decode),1)
        other, = self.radio.decode[0]["interferers"]
        self.assertEqual(other["offset_ns"],20)
        self.assertEqual(bytes.fromhex(other["payload"]),bytes([30])*30)

    def test_no_server_truth_and_isolated_frame_copies(self):
        pair = next(iter(self.net.pairs.values()))
        received = []
        def inspect(now,frames):
            for f in frames:
                self.assertLessEqual(f["available_ns"],now)
                self.assertEqual(set(f),{"source","payload","serial_id","available_ns","data"})
                received.append(f)
                f.clear()
        obj = next(iter(pair.pipeline.nodes.values()))[0]
        with patch.object(obj,"on_serial_frames",inspect,create=True):
            self.step(0)
            self.assertFalse(received)
            next_step = self.step(1)
            self.assertTrue(received)
            self.assertTrue(next_step["consumed"][0]["data"])

    def test_capture_uses_warehouse(self):
        from main import arguments
        opts = arguments(["--rt-capture","--site","a2_base","--output","example.sqlite"])
        self.assertEqual(opts.schedule,"a2_base")
        self.assertEqual(opts.warehouse.name,"a03_people.json")
        self.assertEqual(opts.journal.name,"example.sqlite")
        self.assertEqual(opts.seconds,1)
        self.assertEqual(opts.channel,"auto")
