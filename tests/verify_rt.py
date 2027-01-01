"""Explicit optical geometry and MATLAB integration checks. Optional RT environment."""
import math
from pathlib import Path
import sqlite3
import unittest
import numpy as np
from radio.rt_backend import PathEngine, CARRIERS
from radio.rt_scene import Builder, Warehouse, SITES
from radio.rt_store import read_array, read_paths
from radio.rt_wave import MatlabIQ

C = 299792458
ROOT = Path(__file__).resolve().parents[1]


def geometry(x):
    return {"t":((0.,0.,1.5),0.),"r":((x,0.,1.5),0.)}


class RT(unittest.TestCase):
    def test_friis(self):
        for channel,fc in CARRIERS.items():
            engine = PathEngine({},["t"],["r"],channel=channel,depth=1)
            for d in (1.,3.,10.):
                engine.update({},geometry(d))
                row, = engine.solve()["t","r"]
                self.assertAlmostEqual(row[0]*1e9,d*1e9/C,delta=.01)
                self.assertAlmostEqual(20*math.log10(math.hypot(row[1],row[2])),
                                       20*math.log10(C/(4*math.pi*d*fc)),delta=.1)
                self.assertEqual(row[3],[])

    def test_floor(self):
        b = Builder()
        b.add("floor","slab",(0,0,0),(40,40,0))
        engine = PathEngine(b.meshes(),["t"],["r"],depth=1)
        engine.update({},geometry(4))
        direct,bounce = engine.solve()["t","r"]
        self.assertAlmostEqual(direct[0]*1e9,4e9/C,delta=.01)
        self.assertAlmostEqual(bounce[0]*1e9,5e9/C,delta=.01)
        self.assertEqual(bounce[3][0][:2],["specular","slab"])
        self.assertEqual(len(engine.solve(los=False)["t","r"]),1)

    def test_path_settings(self):
        from radio.rt_capture import arguments
        from radio.rt_options import selected
        b = Builder()
        b.add("floor","slab",(0,0,0),(40,40,0))
        for flags,expected in ((["--no-los"],[5]),(["--no-specular"],[4]),
                               (["--depth","0"],[4]),([],[4,5])):
            opts = arguments(["--output","unused.sqlite","--deterministic","--rays","2048",
                              "--max-paths","4096","--seed","0",*flags])
            e = PathEngine(b.meshes(),["t"],["r"],**selected(opts,prefix=""))
            self.assertEqual(e.settings["samples_per_src"],2048)
            self.assertEqual(e.settings["max_num_paths_per_src"],4096)
            self.assertEqual(e.settings["seed"],0)
            e.update({},geometry(4))
            rows = e.solve()["t","r"]
            self.assertEqual(len(rows),len(expected))
            for row,distance in zip(rows,expected):
                self.assertAlmostEqual(row[0]*1e9,distance*1e9/C,delta=.01)

    def test_occluder(self):
        engine = PathEngine({},["t"],["r"],depth=1)
        for y,expected in ((6,True),(0,False),(6,True)):
            b = Builder()
            b.add("steel","moving",(2,y,1.5),(4,0,3),90)
            engine.update(b.meshes(),geometry(4))
            self.assertEqual(bool(engine.solve(specular_reflection=False)["t","r"]),expected)

    def test_transmission(self):
        b = Builder()
        b.add("window","pane",(2,0,1.5),(8,0,3),90)
        e = PathEngine(b.meshes(),["t"],["r"],transmission=True)
        e.update({},geometry(4))
        ray, = e.solve()["t","r"]
        self.assertEqual(ray[3][0][:2],["transmission","pane"])

    def test_tag_clearance_and_shadow(self):
        from radio.rt_scene import model, Instances, place, tag_mount, LIB
        from pxr import Usd, UsdGeom
        worker = model("Worker")
        self.assertEqual(len(worker),12)
        self.assertFalse(any("Envelope" in name for name,_,_ in worker))
        stage = Usd.Stage.Open(str(LIB/"library/Worker.usda"))
        tag = stage.GetPrimAtPath("/Worker/Body/Tag")
        p = next(iter(tag.GetChildren()))
        bbox = UsdGeom.BBoxCache(Usd.TimeCode.Default(),["default"]).ComputeWorldBound(p).ComputeAlignedRange()
        chest = next(points for name,points,_ in worker if name.endswith("Part_00021"))
        self.assertAlmostEqual(bbox.GetMin()[0],chest[:,0].max(),delta=1e-5)
        self.assertGreater(tag_mount()[0],chest[:,0].max())
        b = Instances()
        place(b,worker,"body","P1",(0.,0.,0.))
        e = PathEngine({},["tag"],["front","rear"],depth=0)
        e.update(b.meshes(),{"tag":(tag_mount(),0.),"front":((2.,0.,1.31),0.),
                              "rear":((-2.,0.,1.31),0.)})
        result = e.solve()
        self.assertTrue(result["tag","front"])
        self.assertFalse(result["tag","rear"])

    def test_shared_lift(self):
        from radio.rt_scene import Instances, model, place
        def positions(z):
            b = Instances()
            place(b,model("Forklift"),"steel","F1",(1.,2.,0.),90,z)
            m = b.meshes()["steel"]
            return {name:m.vertices[m.faces[np.array(m.owners)==name]].mean(axis=(0,1))
                    for name in set(m.owners)}
        a,b = positions(0.),positions(.35)
        self.assertTrue(any("/Lift/" in k for k in a))
        for name in a:
            np.testing.assert_allclose(b[name]-a[name],[0,0,.35 if "/Lift/" in name else 0],atol=1e-5)

    def test_walking_leg_changes_direct_path(self):
        from radio.rt_scene import WorkerMesh, Instances
        engine = PathEngine({},["t"],["r"],depth=0)
        worker = WorkerMesh()
        # A horizontal ray at shin height just ahead of the stationary legs.
        devices = {"t":((.15,-1.,.4),0.),"r":((.15,1.,.4),0.)}
        for phase,clear in [(0,True),(1,False),(0,True),(-1,False)]:
            batch = Instances()
            worker.add(batch,"P1",(0,0,0),phase)
            engine.update(batch.meshes(),devices)
            self.assertEqual(bool(engine.solve()["t","r"]),clear)

    def test_replay_gait(self):
        from pxr import Usd, UsdGeom
        from environments.warehouse.hour import pose_at
        from environments.warehouse.usd_assets import LIB, SWING
        from worker.stage import LimbPose
        from radio.rt_scene import geometry as triangles
        for site,code in SITES.items():
            folder = ROOT/"outputs"/site
            w = Warehouse(folder)
            clip = Usd.Stage.Open(str(folder/(code+"_hour.usda")))
            self.assertEqual(clip.GetTimeCodesPerSecond(),60)
            # The original clip supplies independent USD time samples and composed transforms.
            for who,g in w.gaits.items():
                leg = clip.GetPrimAtPath(f"/Hour/{who}/Body/LegR").GetAttribute("xformOp:rotateY")
                self.assertEqual(leg.GetTimeSamples(),list(g.ticks))
                for tick in (0,23940,23940.34567,215999):
                    self.assertAlmostEqual(leg.Get(tick),17*g.phase(tick),delta=1e-5)
            who = next(n for n,g in w.gaits.items() if abs(g.phase(23940))>.05)
            root = clip.GetPrimAtPath("/Hour/"+who)
            live = Usd.Stage.CreateInMemory()
            live.DefinePrim("/World/Walker/Model","Xform").GetReferences().AddReference(
                str(LIB/"library/Worker.usda"))
            limbs = LimbPose(live,"/World/Walker",w.source["people"][who])
            for ns in (399123456789,399000000000,399123456789):
                t,tc = ns/1e9,ns*60/1e9
                limbs.apply(tc)
                for name in SWING:
                    ref = root.GetChild("Body").GetChild(name).GetAttribute("xformOp:rotateY")
                    self.assertAlmostEqual(limbs.ops[name].Get(),ref.Get(tc),delta=1e-5)
                actors = {n:pose_at(f,t) for n,f in (w.source["tracks"]|w.source["people"]).items()}
                motion = dict(actors=actors,loads=dict.fromkeys(w.source["load_tracks"],t))
                batch,radios = w.frame(ns)
                interactive,live_radios = w.frame(ns,motion)
                self.assertEqual(radios,live_radios)
                body = batch["body"]
                np.testing.assert_array_equal(body.vertices,interactive["body"].vertices)
                np.testing.assert_array_equal(body.faces,interactive["body"].faces)
                cache = UsdGeom.XformCache(Usd.TimeCode(tc))
                expected = []
                for prim in Usd.PrimRange(root):
                    if prim.GetAttribute("rf:occluder").Get():
                        matrix = np.array(cache.GetLocalToWorldTransform(prim))
                        expected.append(triangles(prim)[0]@matrix[:3,:3]+matrix[3,:3])
                ids = np.unique(body.faces[np.array(body.owners)==who])
                np.testing.assert_allclose(body.vertices[ids],np.concatenate(expected),rtol=0,atol=3e-5)
                tag = root.GetChild("Body").GetChild("Tag")
                np.testing.assert_allclose(radios[who+".T1"][0],
                    cache.GetLocalToWorldTransform(tag).ExtractTranslation(),rtol=0,atol=3e-5)

    def test_frame_equivalence(self):
        from radio.rt_scene import Instances, place, pose_at, FPS, load_pose
        for name in SITES:
            w = Warehouse(ROOT/"outputs"/name)
            for ns in (0,328000000000,328001000000,3599000000000,328000000000):
                t = ns/1e9
                reference = Instances()
                for truck,frames in w.source["tracks"].items():
                    p = pose_at(frames,t)
                    place(reference,w.truck,"steel",truck,(*p[:2],0.),p[2],p[3])
                for worker,frames in w.source["people"].items():
                    w.worker.add(reference,worker,pose_at(frames,t),w.gaits[worker].phase(ns*FPS/1e9))
                for key,track in w.source["load_tracks"].items():
                    p = load_pose(track,t)
                    if p:
                        place(reference,w.load,"load","cargo_"+key,p[:3],p[3])
                expected = reference.meshes()
                actual,_ = w.frame(ns)
                repeated,_ = w.frame(ns)
                self.assertEqual(actual.keys(),expected.keys())
                for material,mesh in actual.items():
                    self.assertIs(mesh,repeated[material])
                    self.assertFalse(mesh.vertices.flags.writeable)
                    self.assertEqual(mesh.owners,expected[material].owners)
                    np.testing.assert_array_equal(mesh.vertices,expected[material].vertices)
                    np.testing.assert_array_equal(mesh.faces,expected[material].faces)

    def test_sites(self):
        for name in SITES:
            w = Warehouse(ROOT/"outputs"/name)
            clip = (ROOT/"outputs"/name/(SITES[name]+"_hour.usda")).read_text(encoding="utf8")
            for t in [0,328,3599]:
                meshes,positions = w.frame(t*10**9)
                self.assertEqual(len(positions),66)
                self.assertEqual(len(set(meshes["body"].owners)),50)
                for truck in range(1,5):
                    pts = [positions[f"F{truck}.A{i}"][0] for i in range(1,5)]
                    self.assertAlmostEqual(math.dist(pts[0],pts[1]),.9,delta=.001)
                    self.assertAlmostEqual(math.dist(pts[0],pts[2]),.9*math.sqrt(2),delta=.001)
                    self.assertEqual(pts[0][2],2.10)
            for x,y,z in w.source["anchors_m"]:
                self.assertIn(f"xformOp:translate = ({x},{y},{z})",clip)

    def test_event_wave(self):
        # Known 20-sample delay and complex coefficient. A second application
        # of path loss or carrier phase must change the waveform.
        with MatlabIQ(5,31) as m:
            rays = m.matlab.double([[20./1996800000.,.5,-.75]])
            tx,rx,h,fs = m.engine.mt_event_iq(5.,31.,42.,rays,nargout=4)
            tx,rx = np.asarray(tx).ravel(),np.asarray(rx).ravel()
            self.assertEqual(fs,1996800000)
            self.assertEqual(len(tx),267136)
            self.assertLess(np.linalg.norm(rx[20:20+len(tx)]-(.5-.75j)*tx)/np.linalg.norm(tx),1e-5)
            self.assertLess(np.max(np.abs(rx[:20])),1e-5)
            _,blank,_,_ = m.engine.mt_event_iq(5.,31.,42.,m.matlab.double([]),nargout=4)
            self.assertFalse(np.any(np.asarray(blank)))

    def test_subband_phase(self):
        # The same path referenced to different carriers must reconstruct one gain.
        fs = 1996800000.
        delay,gain = 19.25/fs,0.5-0.75j
        with MatlabIQ(5,31) as m:
            base = m.matlab.double([[delay,gain.real,gain.imag]])
            _,ref,_,_ = m.engine.mt_event_iq(5.,31.,42.,base,nargout=4)
            y = np.asarray(ref).ravel()
            for n in (2,5):
                rays = []
                for j in range(n):
                    offset = 499.2e6*((j+.5)/n-.5)
                    a = gain*np.exp(-2j*np.pi*delay*offset)
                    rays.append([delay,float(a.real),float(a.imag),float(j),float(n)])
                _,rx,_,_ = m.engine.mt_band_iq(5.,31.,42.,m.matlab.double(rays),nargout=4)
                result = np.asarray(rx).ravel()
                target = np.pad(y,(0,len(result)-len(y)))
                self.assertLess(np.linalg.norm(result-target)/np.linalg.norm(y),1e-9)
            # A different delay in the second band must invalidate the coefficient bank.
            rows = [[delay,.5,-.75,0.,2.],[(delay+9/fs),-.3,.7,1.,2.]]
            def impulse(paths):
                _,h = m.engine.mt_band_rx(1.,m.matlab.double(paths),fs,nargout=2)
                return np.asarray(h).ravel()
            np.testing.assert_allclose(impulse(rows),impulse(rows[:1])+impulse(rows[1:]),atol=1e-12)
            # A zero-delay path in only the upper half must leave half the mean gain.
            _,h = m.engine.mt_band_rx(1.,m.matlab.double([[0.,1.,0.,1.,2.]]),fs,nargout=2)
            self.assertAlmostEqual(abs(np.asarray(h).ravel()[0]),0.5,places=8)

    def test_filter(self):
        fs = 1996800000.
        paths = [[[20/fs,.5,-.75]],[],[[12/fs,1.,0.],[12/fs,-1.,0.]],[[41.4/fs,1.,0.]]]
        for channel in CARRIERS:
            with MatlabIQ(channel,31) as m:
                y,_,rate,_ = m.render(paths,True)
                self.assertEqual(rate,fs)
                reference = np.zeros(len(y),complex)
                reference[20] = .5-.75j
                self.assertLess(np.linalg.norm(y[:,0]-reference),1e-5)
                self.assertLess(np.max(np.abs(y[:,1:3])),1e-5)
                power = abs(y[:,3])**2
                self.assertAlmostEqual(np.average(np.arange(len(y)),weights=power),41.4,delta=1.)
                one,_,_,_ = m.render([[]],True)
                self.assertEqual(one.shape,(1,1))
                silent,tx,_,_ = m.render([[],[],[],[]])
                self.assertEqual(silent.shape,(len(tx),4))
                self.assertFalse(np.any(silent))
                signal,tx,_,h = m.render(paths)
                self.assertEqual(len(signal),len(tx)+len(h)-1)
                self.assertLess(np.linalg.norm(signal[:,0]-np.convolve(tx,reference))/np.linalg.norm(tx),1e-5)

    @unittest.skipUnless((ROOT/"outputs/rt_ab/a3_p2_f2.sqlite").is_file(),"sample unavailable")
    def test_rebuild(self):
        db = sqlite3.connect((ROOT/"outputs/rt_ab/a3_p2_f2.sqlite").as_uri()+"?mode=ro",uri=True)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT complete FROM rt_run").fetchone(),(1,))
        with MatlabIQ(5,31) as m:
            for frame in (0,30,99):
                ids = list(range(4*frame+1,4*frame+5))
                y,x,rate,h = m.render([read_paths(db,i) for i in ids])
                np.testing.assert_array_equal(read_array(db,0,"tx")[1],x)
                for col,i in enumerate(ids):
                    fs,saved = read_array(db,i,"rx")
                    self.assertEqual(rate,fs)
                    np.testing.assert_allclose(y[:,col],saved,atol=1e-10,rtol=1e-5)
                    np.testing.assert_array_equal(h[:,col],read_array(db,i,"cir")[1])


if __name__=="__main__":
    unittest.main(verbosity=2)
