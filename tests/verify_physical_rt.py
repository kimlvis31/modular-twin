"""Explicit Phase 18 experiments. Run in the isolated RT environment with src on PYTHONPATH."""
import json
import math
from pathlib import Path
from time import perf_counter
import unittest
import numpy as np

from radio.clearance import Survey, distance, pieces, placed
from radio.device import frequency_plan
from radio.event_rt import ray_rows, spectral_channel
from radio.rt_backend import PathEngine, CARRIERS
from radio.rt_scene import Warehouse, Builder, SITES, ROOF, model, mounted
from radio.rt_wave import MatlabIQ

ROOT = Path(__file__).resolve().parents[1]
C = 299792458.


def solve(mesh,**options):
    e = PathEngine(mesh,["t"],["r"],deterministic=True,**options)
    e.update({},{"t":((0.,0.,1.5),0.),"r":((4.,0.,1.5),0.)})
    return e


class Physical(unittest.TestCase):
    def test_survey(self):
        for site in SITES:
            w = Warehouse(ROOT/"outputs"/site,detailed=True)
            survey = Survey(w,dict(cargo_material="wood"))
            self.assertEqual(len(survey.truck),len(w.truck)+4)
            audit = survey.audit
            self.assertTrue(all(not v["inside"] for v in audit["mount_checks"].values()))
            for key,check in audit["mount_checks"].items():
                self.assertAlmostEqual(check["gap_m"],.023 if key=="tag" else .0375,delta=.0001)
            mesh,positions = w.frame(27_000_000_001)
            self.assertEqual(len(positions),66)
            for i,(x,y,z) in enumerate(ROOF):
                np.testing.assert_allclose(mounted((1,2,90,.4),ROOF[i]),[1-y,2+x,z],atol=.0001)
            print(site,json.dumps(audit["static"]),flush=True)

    def test_contact_and_turn(self):
        from radio.rt_scene import CUBE,UNIT
        box = [("box",UNIT,CUBE)]
        left = pieces(box)
        for x,gap in ((1.05,.05),(1.,0.),(.9,0.)):
            result = distance(left,pieces(placed(box,(x,0,0,0,0))),math.inf)
            self.assertAlmostEqual(result["clearance_m"],gap,places=6)
        truck = model("Forklift")
        tip = pieces([("target",UNIT*.02+[2.,.25,.07],CUBE)])
        for yaw,lift,hit in ((0,0,True),(0,.4,False),(90,0,False)):
            test = distance(pieces(placed(truck,(0,0,0,yaw,lift))),tip,math.inf)
            self.assertEqual(test["clearance_m"]==0,hit)
        rear = pieces([("target",UNIT*.02+[0,-1.,.8],CUBE)])
        self.assertEqual(distance(pieces(placed(truck,(0,0,0,90,0))),rear,math.inf)["clearance_m"],0)
        # A walk across the chassis entirely between two control ticks.
        w = Warehouse(ROOT/"outputs/a3_base",detailed=True)
        s = Survey(w,dict(cargo_material="wood"))
        def frame(y):
            actors = {name:[i*10+20,20,0.,0.] for i,name in enumerate(w.source["tracks"])}
            actors.update({name:[100.,100.,0.,0.] for name in w.source["people"]})
            actors.update(F1=[0.,0.,0.,0.],P1=[0.,y,0.,0.])
            return dict(actors=actors,loads={})
        result = s.evaluate([0,16666666],[frame(-1.),frame(1.)])
        self.assertTrue(result["contacts"])
        self.assertTrue(all(0<h["scene_ns"]<16666666 for h in result["contacts"]))
        self.assertFalse(s.evaluate([0,16666666],[frame(-2.),frame(-1.)])["contacts"])

    def test_paths(self):
        floor = Builder()
        floor.add("floor","slab",(0,0,0),(40,40,0))
        engine = solve(floor.meshes(),depth=1)
        engine.devices["r"].velocity = [1.,0.,0.]
        direct,bounce = engine.solve()["t","r"]
        self.assertAlmostEqual(direct[0]*C,4.,delta=.01)
        self.assertAlmostEqual(bounce[0]*C,5.,delta=.01)
        self.assertAlmostEqual(direct[-1],-CARRIERS[5]/C,delta=.01)
        np.testing.assert_allclose(bounce[3][0][2],[2.,0.,0.],atol=.01)
        plane = Builder()
        plane.add("wall","screen",(2,0,1.5),(2,0,3),90)
        engine = solve(plane.meshes(),depth=1)
        self.assertFalse(engine.solve()["t","r"])
        for key,settings in [("transmission",dict(refraction=True)),
                              ("diffraction",dict(diffraction=True,edge_diffraction=True))]:
            paths = engine.solve(**settings)["t","r"]
            print(key,len(paths),flush=True)
            self.assertTrue(any(step[0]==key for p in paths for step in p[3]))
        engine = solve(floor.meshes(),depth=1,diffuse=True)
        sample = []
        for seed in [31,31,32,33]:
            rows = engine.solve(seed=seed,los=False,specular_reflection=False)["t","r"]
            self.assertTrue(rows and all(r[3][0][0]=="diffuse" for r in rows))
            sample.append([len(rows),sum(p[1]**2+p[2]**2 for p in rows)])
        self.assertEqual(sample[0],sample[1])
        print("diffuse",sample,flush=True)

    def test_payload_material(self):
        from radio.rt_scene import MATERIALS
        panel = Builder()
        panel.add("payload","cargo",(2,0,1.5),(8,0,3),90)
        gains = []
        for material in ("wood","chipboard","plywood"):
            engine = solve(panel.meshes(),depth=1,transmission=True,
                           materials=dict(MATERIALS,payload=(material,.08)))
            ray, = engine.solve()["t","r"]
            self.assertEqual(ray[3][0][:2],["transmission","cargo"])
            self.assertAlmostEqual(ray[0]*C,4.,delta=.01)
            gains.append(complex(ray[1],ray[2]))
        self.assertEqual(len(set(gains)),3)
        print("payload gains",gains,flush=True)

    def test_bands(self):
        # Hold the same scheduled module pair and timestamp for every solver call.
        w = Warehouse(ROOT/"outputs/a3_base",detailed=True)
        audit = Survey(w,dict(cargo_material="wood"))
        mesh,poses = w.frame(328001000000)
        pair = ("F1.A1","P1.T1")
        for channel,fc in CARRIERS.items():
            engine = PathEngine(w.static,[pair[0]],[pair[1]],channel=channel,pattern="cdk-proxy",
                                materials=audit.materials,deterministic=True,max_paths=10000)
            engine.update(mesh,poses)
            baseline = engine.solve()[pair]
            self.assertTrue(baseline)
            if channel==5:
                for key,values in dict(samples_per_src=(1000,10000,100000),max_depth=(1,2,3,5),
                                       max_num_paths_per_src=(1,10,10000),seed=(30,31,32)).items():
                    for val in values:
                        t = perf_counter()
                        paths = engine.solve(**{key:val})[pair]
                        print(key,val,len(paths),sum(p[1]**2+p[2]**2 for p in paths),
                              round((perf_counter()-t)*1000,3),flush=True)
            response = []
            with MatlabIQ(channel,31) as m:
                for mode,n in [("center",None),("carrier",None)]+[("subband",i) for i in (1,2,4,8,16)]:
                    t = perf_counter()
                    frequencies = frequency_plan(channel,fc,mode,n)["frequencies_hz"]
                    groups = [engine.solve(f)[pair] for f in frequencies]
                    seconds = perf_counter()-t
                    if len(groups)==1:
                        self.assertEqual(groups[0],baseline)
                    rf = spectral_channel(groups,frequencies)
                    rays = m.matlab.double(ray_rows(rf))
                    _,_,h,fs = m.engine.mt_band_iq(float(channel),31.,42.,rays,nargout=4)
                    taps = np.asarray(h).ravel()
                    self.assertTrue(np.isfinite(taps).all() and np.linalg.norm(taps)>0)
                    response.append((mode,n,seconds,rf["first_ns"],np.pad(taps,(0,4096-len(taps)))))
            ref = response[-1][-1]
            for mode,n,t,delay,h in response:
                power = abs(h)**2
                print("band",channel,mode,n,round(1000*t,3),round(delay,6),
                      round(10*math.log10(power.sum()),5),np.argmax(power),
                      round(np.linalg.norm(h-ref)/np.linalg.norm(ref),6),
                      round(np.linalg.norm(power-abs(ref)**2)/np.linalg.norm(abs(ref)**2),6),flush=True)


if __name__=="__main__":
    unittest.main(verbosity=2)
