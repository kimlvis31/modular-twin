"""Acceptance criteria for the site runtime. No engines or site data required."""
import json
import os
from contextlib import ExitStack
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase,skipUnless

from controller.experiment import DEFAULT,settings
from core.domains import prepare,topology,engine
from hardware.firmware import configure
from simulation.system import System
from simulation.transport import WiFi
from storage.journal import snapshot,restore
from test_tx_clock import Radio


class SiteSystem(TestCase):
    anchor = "forklift1_a1"
    tag = "worker1"

    def make(self,**overrides):
        cfg = settings(DEFAULT.with_name("dwm3001cdk.json"),legacy_modules=False)
        cfg.update(rt_events={"seed":31},slots=1,rate_hz=10)
        cfg["mac"]["parallel_limit"] = 1
        cfg["radio_profile"].update(clock_ppm=[0,0],jitter_ns=0)
        args = SimpleNamespace(firmware="ds_twr",system=json.dumps(overrides),journal=True)
        configure(cfg,args)
        prepare(cfg,args)
        cfg["system"]["options"].setdefault("period_windows",3)
        scene = dict(radio_scene=dict(modules={self.anchor:dict(device="forklift1"),
                                              self.tag:dict(device=self.tag)}))
        stack = ExitStack()
        self.addCleanup(stack.close)
        return System(cfg,{},"fixed",31,scene,stack,Radio(),"auto")

    def step(self,net,k):
        world = SimpleNamespace(start_s=328,at=lambda t:({self.anchor:[0,0,1],self.tag:[3,0,1]},{}))
        return net.step(dict(step_id=k,t0_ns=k*10**8,t1_ns=(k+1)*10**8),world)

    def test_domains_and_identity(self):
        net = self.make()
        self.assertEqual(len(net.cfg["system"]["engines"]),9)
        self.assertEqual(net.instances(),dict(firmware=2,controller=1,server=1))
        self.assertFalse(net.pairs)
        self.assertIsNot(net.programs[self.anchor],net.programs[self.tag])
        for cfg in [dict(engines={"mcu":"emulator"}),dict(modules={"server":"monitor"}),
                    dict(connections={self.tag:{"port":"uart"}}),dict(interface="fake"),
                    dict(connections={self.anchor:{"engine":"simple"}})]:
            with self.assertRaises(ValueError):
                self.make(**cfg)
        net.cfg["system"]["connections"] = {"other":{"index":1}}
        with self.assertRaisesRegex(ValueError,"Duplicate"):
            topology(net.cfg,dict(net.inventory,other=net.inventory[self.anchor]))

    def test_ports(self):
        for port,expected in (("uart",10000),("J20",667),("J9",1000667)):
            net = self.make(interface=port)
            msg = net.ports.transfer(self.anchor,"up",0,b"A")
            self.assertEqual(msg["done_ns"],expected)
            self.assertEqual(net.ports.receive(msg),b"A")
            self.assertEqual(engine(net.cfg,"wired").independent(net.cfg["system"]),port=="uart")
        for opts,status in (({"initialize_ports":False},"uninitialized"),
                            ({"device_baud":1},"configuration_mismatch")):
            net = self.make(options=opts)
            self.assertEqual(net.ports.transfer(self.anchor,"up",0,b"x")["status"],status)
            self.assertFalse(self.step(net,0)["reports"])

    def test_reconnect_and_buffers(self):
        net = self.make(interface="J20",wired=dict(enumeration_ns=10,buffer_bytes=8),
                        connections={self.anchor:dict(offline=[[100,200]])})
        for t,status in [(0,"enumerating"),(90,"disconnected"),(101,"disconnected"),
                         (205,"enumerating"),(211,"ok")]:
            self.assertEqual(net.ports.transfer(self.anchor,"up",t,b"x")["status"],status)
        self.assertEqual(net.ports.transfer(self.anchor,"up",220,b"123456789")["status"],"overflow")

    def test_wifi_order(self):
        net = self.make(wifi=dict(bps=8000000,latency_ns=2000,capacity=2,mtu=4,offline=[[5000,8000]]))
        wifi = net.computers.wifi
        a = wifi.send(0,"a","b",b"x")
        b = wifi.send(0,"b","a",b"y")
        self.assertEqual((a["done_ns"],b["start_ns"],b["done_ns"]),(3000,1000,4000))
        self.assertEqual(wifi.send(0,"a","b",b"x")["status"],"overflow")
        self.assertEqual(wifi.send(2500,"a","b",b"12345")["status"],"mtu")
        self.assertEqual(wifi.send(4500,"a","b",b"x")["status"],"disconnected")
        self.assertEqual(wifi.send(5100,"a","b",b"x")["status"],"disconnected")

    def test_success_loss_and_time(self):
        net = self.make(options={"controller_ns":200,"server_ns":100})
        row = self.step(net,0)
        sent, = [e for e in row["system_events"] if e["kind"]=="wifi"]
        packet = sent["packet"]
        self.assertEqual(len(row["reports"]),1)
        self.assertEqual(packet["ns"],row["reports"][0]["completed_ns"]+200)
        self.assertEqual(packet["done_ns"],row["reports"][0]["available_ns"])
        self.assertEqual(self.step(net,1)["decisions"][0]["received"],[row["reports"][0]["obs_id"]])
        other = self.make(wifi=dict(loss=1))
        lost = self.step(other,0)
        self.assertEqual(lost["events"],row["events"])
        self.assertFalse(lost["reports"])
        self.assertFalse(self.step(other,1)["decisions"])
        other = self.make()
        other.measure.fail = 1
        fail = self.step(other,0)
        self.assertEqual(len(other.measure.times),1)
        self.assertFalse(fail["reports"])

    def test_queue_resume(self):
        cfg = dict(wifi=dict(latency_ns=150000000,jitter_ns=5000))
        net = self.make(**cfg)
        self.assertFalse(self.step(net,0)["reports"])
        state = json.loads(json.dumps(snapshot(net)))
        restored = self.make(**cfg)
        restore(restored,state)
        for k in range(1,6):
            self.assertEqual(self.step(net,k),self.step(restored,k))
        self.assertEqual(net.summary(),restored.summary())

    def test_feedback_and_monitor(self):
        net = self.make(options=dict(period_windows=0))
        self.assertTrue(any(e["kind"]=="wifi" for e in self.step(net,0)["system_events"]))
        with self.assertRaisesRegex(ValueError,"calendar"):
            next(net.calendar(2))
        net = self.make(modules=dict(controller="relay",server="monitor"))
        row = self.step(net,0)
        self.assertEqual(row["publications"][0]["topic"],"traffic")
        self.assertEqual(row["publications"][0]["value"]["bytes"],6)
        self.assertFalse(row["decisions"])
        self.assertFalse(row["reports"])

    def test_clock_and_timer(self):
        net = self.make(clocks={"forklift1":dict(offset_ns=333,ppm=1000)})
        pc = net.computers
        pc.command(0,"forklift1",dict(op="timer",token="a",after_ns=1001000))
        pc.command(0,"forklift1",dict(op="timer",token="b",after_ns=300))
        pc.command(0,"forklift1",dict(op="cancel",token="b"))
        timers = [e for e in self.step(net,0)["system_events"] if e.get("event")=="timer"]
        self.assertEqual([(e["ns"],e["clock_ns"]) for e in timers],[(1000000,1001333)])

    @skipUnless(os.getenv("QT_QPA_PLATFORM")=="offscreen","requires offscreen Qt")
    def test_system_form(self):
        from PySide6.QtWidgets import QApplication
        from viewer.system_form import SystemForm
        app = QApplication.instance() or QApplication([])
        form = SystemForm()
        self.assertTrue(form.independent())
        form.port.setCurrentIndex(form.port.findData("J9"))
        self.assertFalse(form.independent())
        form.motion(True)
        cfg = json.loads(form.config(2))
        self.assertEqual(cfg["engines"]["physical"],"isaac_sim")
        self.assertEqual(cfg["interface"],"J9")
        self.assertEqual(len(cfg["engines"]),9)
        form.close()
        app.processEvents()
