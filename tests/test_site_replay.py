"""Focused checks for the two local site replays. No external engines or scratch files."""
import csv
import json
import math
import os
from collections import Counter
from itertools import combinations
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from environments.warehouse.sources import DEFAULT_DATA, PROJECT
from environments.warehouse.paper import build_paper
from environments.warehouse.shoe import build_shoe
from environments.warehouse.hour import pose_at, envelope
from environments.warehouse.hour_export import load_pose, carried_track


def intersects(a,b):
    return all(a[i]<b[i+2]-1e-6 and b[i]<a[i+2]-1e-6 for i in (0,1))


def pedestrian(f,t,r=.42):
    x,y=pose_at(f,t)[:2]
    u,v=pose_at(f,t+1)[:2]
    return min(x,u)-r,min(y,v)-r,max(x,u)+r,max(y,v)+r


class SiteReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.paper=build_paper()
        cls.shoe=build_shoe()

    def test_stock_and_sources(self):
        s=self.paper
        path=DEFAULT_DATA/'A02_WEPAStacks'
        raw=json.loads((path/'2_orders.json').read_text(encoding='utf-8-sig'))
        self.assertEqual([(i,*r) for i,r in enumerate(raw) if 86466<=r[2]<90066],
                         [(e['source_index'],'delivery',e['sku'],e['requested_s']+86466,e['dock'],
                           e['batch'],e['week']) for e in s['events']])
        self.assertEqual(Counter(e['dock'] for e in s['events']),{1:41,2:53,3:55,4:31})
        original=json.loads((path/'3_initial_fill_lvl.json').read_text(encoding='utf-8-sig'))
        self.assertEqual(Counter(str(v[1]) for v in s['initial_units']),original)
        self.assertEqual(len(s['initial_units'])+len(s['events']),14122)
        slots={(i,j) for i,j,n in s['stock']}
        for e in s['events']:
            pos=e['row'],e['col']
            self.assertNotIn(pos,slots)
            slots.add(pos)
            self.assertLessEqual(e['requested_s'],e['start_s'])
            self.assertLess(e['picked_s'],e['dropped_s'])
            load=carried_track(s,e['cargo'])
            for k,loc in [('picked_s','from_m'),('dropped_s','to_m')]:
                self.assertLess(math.dist(load_pose(load,e[k])[:3],[*e[loc],0]),.001)
        self.assertTrue(all(s['grid'][i][j]==0 for i,j in slots))

    def test_paper_crossings(self):
        s=self.paper
        self.assertTrue(s['yields'])
        static={(r,c) for r,c,n in s['stock']}
        visits={(e['row'],e['col']):e for e in s['events']}
        for t in range(s['duration_s']):
            bodies=[envelope(pose_at(f,t),pose_at(f,t+1)) for f in s['tracks'].values()]
            bodies.extend(pedestrian(f,t,.5) for f in s['people'].values())
            for a,b in combinations(bodies,2):
                self.assertFalse(intersects(a,b),(t,a,b))
            for k,(l,b,r,u) in enumerate(bodies):
                for i in range(int(73.5-u/1.4)-1,int(73.5-b/1.4)+2):
                    for j in range(int(l/1.4)-1,int(r/1.4)+2):
                        x,y=1.4*j+.7,102.9-1.4*i
                        if not intersects((l,b,r,u),(x-.5,y-.5,x+.5,y+.5)):
                            continue
                        self.assertNotIn((i,j),static,(t,k,i,j))
                        e=visits.get((i,j))
                        if e and t>=e['dropped_s']:
                            self.assertTrue(k<3 and e['truck']==f'F{k+1}' and t<e['cleared_s'],(t,k,i,j))
        for w in s['yields']:
            f=s['tracks'][w['truck']]
            self.assertEqual(pose_at(f,w['begin_s']),pose_at(f,w['end_s']))

    def test_waves(self):
        s=self.shoe
        self.assertEqual((len(s['events']),len(s['picks']),len(s['missing'])),(50,1161,12))
        self.assertEqual({p['location'] for p in s['missing']},{'RC-01'})
        self.assertTrue(all('x_m' not in p for p in s['missing']))
        self.assertEqual(sum(bool(e['missing']) for e in s['events']),5)
        with (DEFAULT_DATA/'A05_Footwear_WMS/Picking_Wave.csv').open(encoding='utf-8-sig') as f:
            rows=list(csv.reader(f,delimiter=';'))[1:]
        found=[(v['source_index'],v['wave'],v['location'],v['qty']) for v in s['picks']+s['missing']]
        self.assertEqual(sorted(found),[(i,r[0],r[4].strip(),int(r[3])) for i,r in enumerate(rows)
                                        if 33168<=int(r[0])<=33217])
        for p in s['picks']:
            f=s['people'][p['worker']]
            self.assertLess(math.dist(pose_at(f,p['arrive_s'])[:2],(p['x_m'],p['y_m'])),.001)
            self.assertEqual(pose_at(f,p['arrive_s']),pose_at(f,p['done_s']))
        for e in s['events']:
            self.assertLessEqual(e['requested_s'],e['start_s'])
            self.assertLess(e['dropped_s'],e['returned_s'])

    def test_base_sites(self):
        from environments.warehouse.base import SITES, populate
        from environments.warehouse.hour import build_hour
        from environments.warehouse.people import PeopleTimeline, MountedWindow
        from controller.experiment import settings,DEFAULT,make_scene
        from environments.warehouse.people import select_schedule
        from viewer.hour_remote import recording
        from viewer.hour_isaac import check_recording
        from main import arguments
        from contextlib import redirect_stderr
        import io
        with redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
            arguments(['--radio','geometry'])
        sources={'A02':self.paper,'A05':self.shoe,'A03':build_hour(storage='COL',traffic='priority')}
        for key,site in SITES.items():
            source=sources[site]
            scene=populate(source,site)
            self.assertEqual(scene['duration_s'],3600)
            for group,count in [('tracks',4),('people',50)]:
                self.assertEqual(len(scene[group]),count)
                for name,frames in scene[group].items():
                    self.assertEqual(frames[-1][0],3600)
                    self.assertGreater(len({tuple(f[1:3]) for f in frames}),1)
                    if name in source[group]:
                        for t in (0,1650.5,3599.9,3600):
                            self.assertLess(math.dist(pose_at(source[group][name],t),pose_at(frames,t)),1e-6)
            folder=PROJECT/'outputs'/key
            if not (folder/'schedule.json').exists():
                continue
            self.assertEqual(check_recording(PROJECT,recording(folder)),folder/(site+'_hour.usda'))
            cfg=settings(DEFAULT.with_name('a03_people.json'))
            select_schedule(cfg,key)
            model=make_scene(cfg)
            ts=PeopleTimeline(model)
            self.assertEqual(len(model['radio_scene']['modules']),66)
            for k in (0,961,24440,35999):
                win=MountedWindow(model,ts.poses(0,k,6),0,(ts,{}))
                points,_=win.at(k*100000000+567890)
                for f in range(1,5):
                    pts=[points[f'forklift{f}_a{i}'] for i in range(1,5)]
                    for i in range(4):
                        self.assertAlmostEqual(math.dist(pts[i],pts[(i+1)%4]),.90)
                        self.assertAlmostEqual(pts[i][2],2.10)
                    self.assertAlmostEqual(math.dist(pts[0],pts[2]),math.sqrt(2)*.9)

    def test_saved_recordings(self):
        os.environ['QT_QPA_PLATFORM']='offscreen'
        from PySide6.QtWidgets import QApplication
        from viewer.hour_isaac import check_recording
        from viewer.hour_remote import recording
        from viewer.library import entries,open_record,OUTPUTS
        from main import arguments
        app=QApplication.instance() or QApplication([])
        recordings={path for path,_,_ in entries(OUTPUTS)}
        for s in (self.paper,self.shoe):
            site=s['site']
            self.assertEqual(arguments(['--site-hour',site]).site_hour,site)
            folder=OUTPUTS/(site.lower()+'_hour')
            if not (folder/'schedule.json').exists():
                self.skipTest('Saved site replays not available')
            if (OUTPUTS/f'a{site[-1]}_base/schedule.json').exists():
                self.assertNotIn(folder/'schedule.json',recordings)
            else:
                self.assertIn(folder/'schedule.json',recordings)
            self.assertEqual(check_recording(PROJECT,recording(folder)),folder/(site+'_hour.usda'))
            viewer=open_record(folder/'schedule.json')
            try:
                self.assertEqual(viewer.scene['events'],s['events'])
                self.assertEqual(viewer.scene['tracks'],s['tracks'])
                self.assertEqual(viewer.scene['people'],s['people'])
                self.assertTrue(viewer.panes.available)
                viewer.resize(1360,820)
                viewer.show()
                app.processEvents()
                self.assertEqual(viewer.t,0)
                for i,e in enumerate(s['events']):
                    viewer.table.selectRow(i)
                    expected=e['picked_s']+1 if site=='A05' else (e['picked_s']+e['dropped_s'])/2
                    self.assertEqual(viewer.t,expected)
                    self.assertFalse(viewer.perceived.fixes)
                viewer.seek(3600)
                self.assertFalse(viewer.map.grab().isNull())
                viewer.panes.mode.setCurrentIndex(1)
                app.processEvents()
                self.assertFalse(viewer.panes.model.grab().isNull())
                actor=next(iter(s['people']))
                viewer.panes.focus(actor)
                self.assertEqual(viewer.panes.model.follow,actor)
                viewer.seek(s['duration_s'])
                self.assertEqual(sum(viewer.table.item(i,5).text()=='Partial' for i in range(len(s['events']))),
                                 5 if site=='A05' else 0)
            finally:
                viewer.close()

    def test_footwear_aisles(self):
        s=self.shoe
        self.assertEqual(Counter(v[2] for v in s['racks']),{'Rack':141,'Bridge':9})
        self.assertEqual(len(s['people']),8)
        shelves=[(x-1.83,y-.76,x+1.83,y+.76) for x,y,kind in s['racks'] if kind=='Rack']
        for t in range(s['duration_s']):
            bodies=[pedestrian(f,t) for f in s['people'].values()]
            for a,b in combinations(bodies,2):
                self.assertFalse(intersects(a,b),(t,a,b))
            for a in bodies:
                self.assertFalse(any(intersects(a,b) for b in shelves if a[0]<b[2] and b[0]<a[2]),(t,a))


if __name__=='__main__':
    unittest.main(verbosity=2)
