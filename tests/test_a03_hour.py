"""Independent checks for the A03 first-hour work order replay only."""
from collections import Counter
from itertools import combinations
import json
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from environments.warehouse.hour import build_hour, inventory, summary, pose_at, conflict, envelope
from environments.warehouse.hour_export import carried_track, load_pose, load_hour, make_usd
from environments.warehouse.sources import DEFAULT_DATA


class FirstHour(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene=build_hour()
        cls.events=cls.scene['events']
        cls.by_id={(e['cargo'],e['leg']):e for e in cls.events}
        cls.raw=json.loads((DEFAULT_DATA/'A03_CROSSStacks'/'2_orders.json').read_text(encoding='utf-8-sig'))

    def test_sources(self):
        expected=[(i,r[1],r[0],r[2],r[3]) for i,r in enumerate(self.raw) if 0<=r[2]<3600]
        actual=[(e['source_index'],e['cargo'],{'in':'delivery','out':'retrieval'}[e['leg']],
                 e['requested_s'],e['dock']) for e in self.events]
        self.assertEqual(expected,actual)
        self.assertEqual(Counter(e['leg'] for e in self.events),{'in':54,'out':12})
        self.assertEqual(sum(e['requested_s']==3480 for e in self.events),3)
        self.assertEqual(self.by_id[1,'in']['from_m'],[34.65,.55])
        self.assertEqual(self.by_id[1,'out']['to_m'],[17.05,67.65])

    def test_causality_and_resources(self):
        vehicles={}; doors={}; slots=set()
        for e in self.events:
            times=[e[k+'_s'] for k in ('requested','ready','start','present','picked','dropped','cleared','returned')]
            self.assertEqual(sorted(times),times)
            self.assertGreaterEqual(e['start_s'],vehicles.get(e['truck'],0))
            self.assertGreaterEqual(e['start_s'],doors.get(e['dock'],0))
            vehicles[e['truck']]=e['returned_s']
            doors[e['dock']]=e['cleared_s'] if e['leg']=='out' else e['picked_s']
            pos=e['row'],e['col']
            if e['leg']=='in':
                self.assertNotIn(pos,slots)
                self.assertEqual(self.scene['grid'][pos[0]][pos[1]],0)
                slots.add(pos)
            else:
                prior=self.by_id[e['cargo'],'in']
                self.assertGreaterEqual(e['start_s'],prior['cleared_s'])
                self.assertEqual(e['from_m'],prior['to_m'])
        self.assertEqual([self.by_id[43,leg]['requested_s'] for leg in ('in','out')],[2760,2760])
        self.assertEqual(len(slots),54)

    def test_inventory_at_each_transfer(self):
        for t in sorted({0,3600,self.scene['duration_s']} |
                        {e[k] for e in self.events for k in ('requested_s','picked_s','dropped_s')}):
            s=inventory(self.events,t)
            ins=[e for e in self.events if e['requested_s']<=t and e['leg']=='in']
            self.assertEqual(set(s),{e['cargo'] for e in ins})
            self.assertEqual(sum(v=='stored' for v in s.values()),sum(e['dropped_s']<=t for e in ins)-
                             sum(e['leg']=='out' and e['picked_s']<=t for e in self.events))
            for truck in self.scene['tracks']:
                self.assertLessEqual(list(s.values()).count(truck),1)
        self.assertEqual(inventory(self.events,0),{1:'queued'})
        f=summary(self.scene,self.scene['duration_s'])
        self.assertEqual((f['completed'],f['stored'],f['outbound_done'],f['pending']),(66,42,12,0))

    def test_hour_boundary(self):
        h=summary(self.scene,3600)
        done=sum(e['dropped_s']<=3600 for e in self.events)
        self.assertEqual((h['completed'],h['pending']),(done,66-done))
        self.assertEqual(h['stored']+h['carried']+h['at_dock']+h['in_queue']+h['outbound_done'],54)

    def test_vehicle_envelopes_including_parked(self):
        tracks=self.scene['tracks']
        self.assertEqual(len(tracks),4)
        for f in tracks.values():
            self.assertTrue(all(a[0]<b[0] for a,b in zip(f,f[1:])))
            self.assertTrue(all(a[1]==b[1] or a[2]==b[2] for a,b in zip(f,f[1:])))
        for t in range(self.scene['duration_s']):
            boxes=[envelope(pose_at(f,t),pose_at(f,t+1)) for f in tracks.values()]
            for a,b in combinations(boxes,2):
                self.assertFalse(conflict(a,b),(t,a,b))
            for x,y,u,v in boxes:
                self.assertGreaterEqual(x,1.17)
                self.assertLessEqual(u,96.73)
                if y<1.17 or v>67.03:
                    docks=[i for i,code in enumerate(self.scene['grid'][61 if y<1.17 else 0])
                           if code==(-3 if y<1.17 else -4)]
                    self.assertTrue(any(abs((x+u)/2-(i+.5)*1.1)<.001 for i in docks))
                    self.assertLess(u-x,1.86)

    def test_parked_freight_clearance(self):
        slots=[]
        for e in self.events:
            if e['leg']=='in':
                x,y=e['to_m']
                out=self.by_id.get((e['cargo'],'out'))
                slots.append((e['cleared_s'],out['present_s'] if out else self.scene['duration_s'],
                              (x-.5,y-.48,x+.5,y+.48)))
        for t in range(self.scene['duration_s']):
            stored=[box for begin,end,box in slots if begin<=t<end]
            for name,f in self.scene['tracks'].items():
                bounds=envelope(pose_at(f,t),pose_at(f,t+1))
                self.assertFalse(any(conflict(bounds,s) for s in stored),(t,name,bounds))

    def test_hour_cli(self):
        from main import arguments
        args=arguments(['--a03-hour','--desktop'])
        self.assertTrue(args.a03_hour and args.desktop)
        self.assertFalse(args.warehouse)
        args=arguments(['--replay-hour','outputs/a03_hour'])
        self.assertEqual(args.replay_hour,Path('outputs/a03_hour'))
        self.assertFalse(args.warehouse or args.a03_hour)

    def test_desktop(self):
        os.environ['QT_QPA_PLATFORM']='offscreen'
        from PySide6.QtWidgets import QApplication
        from viewer.hour_view import HourViewer
        app=QApplication.instance() or QApplication([])
        folder=Path(__file__).resolve().parents[1]/'outputs'/'a03_hour'
        saved=(folder/'schedule.json').exists()
        scene=load_hour(folder) if saved else self.scene
        self.assertEqual(scene,self.scene)
        viewer=HourViewer(scene,folder if saved else None)
        try:
            viewer.show()
            app.processEvents()
            self.assertEqual(viewer.table.rowCount(),66)
            self.assertFalse(viewer.map.grab().isNull())
            self.assertFalse(hasattr(viewer,'photo'))
            self.assertFalse(hasattr(viewer.panes,'small'))
            self.assertFalse(hasattr(viewer.panes,'status'))
            self.assertEqual(list(viewer.controls.buttons), ['Ground Truth','Perceived','Log','Sensors'])
            panels = [viewer.panes.large, viewer.perceived, viewer.table, viewer.sensors]
            self.assertEqual([viewer.split.indexOf(panel) for panel in [viewer.views,*panels[2:]]], [0,1,2])
            self.assertEqual([viewer.views.indexOf(panel) for panel in panels[:2]], [0,1])
            self.assertEqual(viewer.panes.mode.pos().toTuple(), (10,10))
            self.assertIs(viewer.panes.mode.parent(), viewer.panes.large)
            self.assertEqual(viewer.perceived.mode.pos().toTuple(), (10,10))
            pane = viewer.panes
            self.assertIs(pane.swap.parent(), pane.large)
            self.assertEqual(pane.swap.x()+pane.swap.width(),pane.large.width()-10)
            self.assertEqual(pane.swap.y(),10)
            self.assertFalse(pane.swap.geometry().intersects(pane.mode.geometry()))
            for width in (250,600):
                pane.large.resize(width,320)
                app.processEvents()
                self.assertFalse(pane.swap.geometry().intersects(pane.resolution.geometry()))
                self.assertEqual(pane.swap.x()+pane.swap.width(),pane.large.width()-10)
                self.assertGreaterEqual(pane.resolution.x(),10)
                if width == 250:
                    self.assertEqual(pane.resolution.y(),pane.swap.y()+pane.swap.height()+6)
                else:
                    self.assertEqual(pane.resolution.y(),pane.swap.y())
            for mask in range(16):
                for i, button in enumerate(viewer.controls.buttons.values()):
                    button.setChecked(bool(mask & (1 << i)))
                app.processEvents()
                self.assertEqual([w.isVisible() for w in panels],
                                 [bool(mask & (1 << i)) for i in range(4)])
                self.assertEqual(viewer.views.isVisible(),bool(mask & 3))
                if mask & 3 == 3:
                    self.assertLess(panels[0].geometry().bottom(),panels[1].y())
                    self.assertEqual(panels[0].width(),panels[1].width())
                self.assertFalse(viewer.perceived.fixes)
            for i,e in enumerate(self.events):
                viewer.table.selectRow(i)
                self.assertEqual(viewer.t,e['requested_s'])
            viewer.seek(300)
            viewer.play.click()
            self.assertEqual(viewer.play.accessibleName(),'Pause')
            self.assertFalse(viewer.play.icon().isNull())
            viewer.stop.click()
            self.assertEqual((viewer.playing,viewer.t,viewer.play.accessibleName()),(False,0,'Play'))
            viewer.seek(3599.95)
            viewer.toggle()
            viewer.last_tick-=.5
            viewer.advance()
            self.assertEqual(viewer.t,3600)
            self.assertFalse(viewer.playing)
            self.assertEqual(viewer.clock.text(),'01:00:00')
            self.assertLess(viewer.slider.geometry().right(),viewer.clock.x())
            self.assertLess(viewer.clock.geometry().right(),viewer.total.x())
            self.assertEqual(viewer.total.text(),'01:06:03')
            self.assertEqual(viewer.clock.font().pixelSize(),17)
            self.assertEqual(viewer.total.font().pixelSize(),17)
            self.assertLessEqual(abs(viewer.clock.geometry().center().y()-viewer.slider.geometry().center().y()),1)
            self.assertFalse(hasattr(viewer,'metrics'))
            from PySide6.QtWidgets import QPushButton
            removed={'Swap views','Free camera','One hour','Last delivery','All returned','Start','Request',
                     'Dispatch','Pickup','Drop-off','Transport view'}
            self.assertTrue(removed.isdisjoint(b.text() for b in viewer.findChildren(QPushButton)))
            viewer.toggle()
            viewer.last_tick-=.5
            viewer.advance()
            self.assertGreater(viewer.t,3600)
            viewer.seek(scene['duration_s'])
            self.assertTrue(all(viewer.table.item(i,5).text()=='Done' for i in range(66)))
        finally:
            viewer.close()

    def test_cargo_endpoints(self):
        for e in self.events:
            track=carried_track(self.scene,e['cargo'])
            for key,point in [('picked_s','from_m'),('dropped_s','to_m')]:
                x,y,z,_=load_pose(track,e[key])
                self.assertAlmostEqual(x,e[point][0],places=5)
                self.assertAlmostEqual(y,e[point][1],places=5)
                self.assertAlmostEqual(z,0,places=5)
            if e['leg']=='out':
                self.assertIsNone(load_pose(track,e['cleared_s']))
            else:
                self.assertIsNone(load_pose(track,e['present_s']-.01))

    def test_repeatable_clip(self):
        self.assertEqual(build_hour(),self.scene)
        clip=make_usd(self.scene,Path.cwd())
        self.assertEqual(clip.count('def Xform "Cargo_'),54)
        self.assertEqual(clip.count('Forklift.usda@'),4)
        self.assertIn('over "Inspector_01" (active = false)',clip)
        self.assertIn('endTimeCode = '+str(self.scene['duration_s']*60),clip)


class PedestrianReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mixed={p:build_hour(storage=p,traffic='priority') for p in ('COL','CTD')}
        cls.raw=json.loads((DEFAULT_DATA/'A03_CROSSStacks'/'2_orders.json').read_text(encoding='utf-8-sig'))

    def test_page_and_target_independence(self):
        os.environ['QT_QPA_PLATFORM']='offscreen'
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication
        from viewer.library import MainWindow, OUTPUTS
        from viewer.hour_remote import Location
        from viewer.hour_view import HourViewer
        app=QApplication.instance() or QApplication([])
        targets=[('Local',Location()),('one',Location(True,'one')),('two',Location(True,'two'))]
        with patch('viewer.library.registered_targets',return_value=targets):
            window=MainWindow(OUTPUTS)
            try:
                window.show()
                app.processEvents()
                self.assertIs(window.pages.currentWidget(),window.home)
                self.assertIsNone(window.record)
                from PySide6.QtWidgets import QPushButton
                self.assertTrue({'Settings','Start Isaac Sim','Stop Isaac Sim'}.isdisjoint(
                    b.text() for b in window.findChildren(QPushButton)))
                self.assertEqual(window.target.currentText(),'Local')
                self.assertEqual(window.target.count(),3)
                window.target.setCurrentIndex(2)
                window.target.activated.emit(2)
                window.navigate('Replay')
                self.assertIsNone(window.record)
                window.install(HourViewer(self.mixed['COL']),None)
                self.assertEqual(window.panes.location.host,'two')
                window.record.seek(234.5)
                window.target.setCurrentIndex(1)
                window.target.activated.emit(1)
                self.assertEqual(window.record.t,234.5)
                self.assertEqual(window.panes.location.host,'one')
                self.assertIsNone(window.panes.renderer)
                window.navigate('Simulate')
                page=window.simulation
                self.assertEqual({k:box.currentData() for k,box in page.choices.items()},
                                 page.config['modules'])
                window.navigate('Replay')
                self.assertEqual(window.record.t,234.5)
                window.record.play.click()
                with patch.object(window,'confirm_exit',return_value=False) as ask:
                    window.navigate('Simulate')
                    ask.assert_called_once_with('Replay')
                    self.assertTrue(window.record.playing)
                    self.assertIs(window.pages.currentWidget(),window.replay)
                    self.assertEqual(window.record.t,234.5)
                with patch.object(window,'confirm_exit',return_value=True) as ask:
                    window.navigate('Simulate')
                    ask.assert_called_once_with('Replay')
                    self.assertFalse(window.record.playing)
                    self.assertIs(window.pages.currentWidget(),page)
                with patch.object(page,'running',return_value=True), \
                        patch.object(window,'confirm_exit',return_value=False) as ask:
                    window.navigate('Replay')
                    ask.assert_called_once_with('Simulation')
                    self.assertIs(window.pages.currentWidget(),page)
                window.navigate('Home')
                self.assertEqual(window.target.currentText(),'one')
            finally:
                window.close()

    def test_session_upload(self):
        import io
        import tempfile
        from viewer.hour_isaac import receive_recording
        from viewer.hour_remote import recording, scene_files
        from viewer.library import OUTPUTS
        root=os.getenv('MT_TEST_DIR')
        folder=OUTPUTS/'a3_base' if (OUTPUTS/'a3_base').is_dir() else OUTPUTS/'a03_people/COL'
        if not root or not (folder/'A03_hour.usda').is_file():
            self.skipTest('Requires test directory and saved COL clip')
        info=recording(folder)
        layers=scene_files(folder,info)
        info['sizes']={k:len(v) for k,v in layers.items()}
        data=b''.join(layers.values())
        with tempfile.TemporaryDirectory(dir=root) as directory:
            path=receive_recording(Path(directory),info,io.BytesIO(data))
            self.assertEqual(path.read_bytes(),layers['clip'])
            self.assertEqual(len(list(Path(directory).rglob('*.usda'))),8)
            self.assertFalse((path.parent.parent/'CTD').exists())
        self.assertFalse(Path(directory).exists())
        base=OUTPUTS/'a03_hour'
        if (base/'A03_hour.usda').is_file():
            truck=recording(base)
            deps=scene_files(base,truck)
            self.assertIn('library/Worker',deps)
            truck['sizes']={k:len(v) for k,v in deps.items()}
            with tempfile.TemporaryDirectory(dir=root) as directory:
                clip=receive_recording(Path(directory),truck,io.BytesIO(b''.join(deps.values())))
                self.assertEqual(clip.read_bytes(),deps['clip'])
        with tempfile.TemporaryDirectory(dir=root) as directory:
            with self.assertRaises(ValueError):
                receive_recording(Path(directory),info,io.BytesIO(data[:-1]))
        self.assertFalse(Path(directory).exists())

    def test_uwb_server_time_and_seek(self):
        from PySide6.QtWidgets import QApplication
        from viewer.sensors import Sensors
        from storage.readings import inputs_for
        os.environ['QT_QPA_PLATFORM']='offscreen'
        app=QApplication.instance() or QApplication([])
        pair=['forklift1','worker1']
        obs=dict(pair=pair,obs_id='a',exchange_id='q',status='ok',range_m=2.01234567891,
                 measured_ns=1_000_001,completed_ns=1_001_234,available_ns=105_001_234)
        frames=[]
        for k in range(6):
            d=dict(pair=pair,received=['a'] if k==2 else [],age_ns=None,stale=k>=4)
            if k>=2:
                d.update(age_ns=k*100_000_000-obs['measured_ns'],
                         range_m=obs['range_m'] if k<4 else None)
            result=dict(decisions=[d],attempts=[dict(report=obs)] if k==0 else [])
            frames.append(dict(k=k,results={'run':result}))
        data=dict(frames=frames,config=dict(rate_hz=10))
        panel=Sensors(data)
        panel.show()
        try:
            for k,state in [(1,'No data'),(2,'New'),(3,'Held'),(5,'Stale'),(0,'No data')]:
                panel.present(k,'run',frames[k]['results']['run']['decisions'])
                self.assertEqual(panel.table.item(1,1).text(),state)
                if k>=2:
                    self.assertEqual(panel.table.item(2,1).text(),str(obs['range_m']))
                    self.assertEqual(panel.table.item(6,1).text(),'200000000')
                    self.assertEqual(int(panel.table.item(7,1).text()),k*100_000_000-obs['measured_ns'])
            panel.present(None)
            self.assertEqual(panel.table.rowCount(),0)
            snapshot=panel.inputs[3][1]
            sampled=[dict(frames[3],server_inputs=snapshot)]
            self.assertEqual(list(inputs_for(sampled,10))[0][1]['run'][0]['available_ns'],105_001_234)
            partial=list(inputs_for(frames[3:],10))[0][1]['run'][0]
            self.assertNotIn('available_ns',partial)
            self.assertNotIn('read_ns',partial)
        finally:
            panel.close()

    def test_sensor_object_and_module(self):
        from PySide6.QtWidgets import QApplication
        from viewer.sensors import Sensors
        os.environ['QT_QPA_PLATFORM']='offscreen'
        app=QApplication.instance() or QApplication([])
        modules = dict(a=dict(device='forklift1',name='Anchor 1'),
                       b=dict(device='forklift1',name='Anchor 2'),
                       c=dict(device='forklift2',name='Anchor 1'),
                       w=dict(device='worker1',name='Tag 1'))
        rows = [dict(pair=[name,'w'],read_ns=0,measured_ns=0,range_m=distance)
                for name,distance in zip('abc',(1.,2.,3.))]
        data=dict(scene=dict(radio_scene=dict(modules=modules)),config=dict(rate_hz=10),
                  frames=[dict(k=0,results={'r':dict(decisions=[])},server_inputs={'r':rows})])
        panel=Sensors(data)
        panel.show()
        try:
            panel.present(0,'r')
            self.assertEqual(panel.module.currentText(),'Anchor 1')
            panel.module.setCurrentIndex(0)
            self.assertEqual(panel.table.rowCount(),18)
            panel.module.setCurrentText('Anchor 2')
            self.assertEqual(panel.table.rowCount(),9)
            self.assertEqual(panel.table.item(2,1).text(),'2.0')
            panel.device.setCurrentText('Forklift 2')
            self.assertEqual(panel.module.currentText(),'Anchor 1')
            self.assertEqual(panel.table.item(2,1).text(),'3.0')
            panel.device.setCurrentText('Worker 1')
            self.assertEqual(panel.module.currentText(),'Tag 1')
            self.assertEqual(panel.table.rowCount(),27)
            self.assertIn('P1 Tag 1',panel.table.item(0,1).text())
        finally:
            panel.close()

    @unittest.skipUnless(os.getenv('MT_TEST_DIR'),'Requires an isolated journal directory')
    def test_people_journal(self):
        from PySide6.QtWidgets import QApplication
        from controller.experiment import launch, DEFAULT
        from main import arguments
        from storage.journal import audit_journal, unpack
        from viewer.library import open_record
        from uuid import uuid4
        import math
        import sqlite3
        os.environ['QT_QPA_PLATFORM']='offscreen'
        app=QApplication.instance() or QApplication([])
        for policy in ('COL','CTD'):
            path=Path(os.environ['MT_TEST_DIR'])/(uuid4().hex+'.sqlite')
            args=arguments(['--warehouse',str(DEFAULT.with_name('a03_people.json')),
                            '--storage',policy,'--start-s','2444','--seconds','2','--record',str(path)])
            summary=launch(args)
            self.assertEqual(summary['actors'],12)
            self.assertEqual(audit_journal(path)['links'],20*128*2)
            self.assertTrue(all(r['attempts']>0 for r in summary['runs'].values()))
            v=open_record(path)
            v.show()
            try:
                self.assertEqual(v.begin,2444)
                self.assertEqual(v.pair.count(),128)
                self.assertEqual(v.sensors.device.count(),13)
                self.assertEqual(v.run['frames'][0]['server_inputs']['31/fixed'][0].get('range_m'),None)
                for k in (19,12,3,0,11):
                    v.slider.setValue(k)
                    app.processEvents()
                    self.assertEqual(v.reading_key[0],k)
                    self.assertEqual(v.sensors.selection[0],k)
                    frame=v.run['frames'][k]
                    self.assertEqual(len(frame['poses']),12)
                    for pose in frame['poses']:
                        name=pose['body_id']
                        worker=name.startswith('worker')
                        src='people' if worker else 'tracks'
                        id=('P' if worker else 'F')+name[-1]
                        x,y,yaw,_=pose_at(self.mixed[policy][src][id],2444+k/10)
                        self.assertLess(math.dist([x,y],pose['p_m'][:2]),1e-8)
                        self.assertAlmostEqual(math.sin(math.radians(yaw)/2),pose['q_wxyz'][3],places=8)
                    self.assertFalse(v.perceived.fixes)
                v.sensors.device.setCurrentText('Forklift 2')
                for i in range(1,5):
                    v.sensors.module.setCurrentText(f'Anchor {i}')
                    self.assertEqual(v.sensors.table.rowCount(),8*9)
                    self.assertIn(f'F2 Anchor {i}',v.sensors.table.item(0,1).text())
                v.sensors.module.setCurrentIndex(0)
                self.assertEqual(v.sensors.table.rowCount(),32*9)
                v.sensors.device.setCurrentText('Worker 3')
                self.assertEqual(v.sensors.table.rowCount(),16*9)
                v.condition.setCurrentIndex(1)
                self.assertEqual(v.sensors.selection[1],v.condition.currentData())
                v.seek(0)
                self.assertEqual(v.t,2444)
                v.toggle()
                v.last_tick-=3
                v.advance()
                self.assertEqual(v.t,2446)
                self.assertFalse(v.playing)
            finally:
                v.close()
            db=sqlite3.connect(path)
            try:
                reports={}
                seen=0
                for k,blob in db.execute('SELECT k,payload FROM steps ORDER BY k'):
                    row=unpack(blob)
                    for mode,result in row['results'].items():
                        for reading in row['server_inputs'][mode]:
                            if reading.get('read_ns')!=k*100_000_000:
                                continue
                            obs=reports[mode,reading['obs_id']]
                            self.assertLessEqual(obs['available_ns'],reading['read_ns'])
                            self.assertEqual(reading,dict(obs,read_ns=k*100_000_000))
                            seen+=1
                        for attempt in result['attempts']:
                            if 'report' in attempt:
                                obs=attempt['report']
                                reports[mode,obs['obs_id']]=obs
                self.assertGreater(seen,0)
            finally:
                db.close()

    def test_perceived_has_no_simulated_poses(self):
        from viewer.perceived import map_fixes
        state=dict(valid=True,frame_id='radial_F1',p_m=[4.,0.,0.],object_id='P2')
        d=dict(states=[state],range_m=4.)
        self.assertEqual(map_fixes(d,98,69),{})
        state.update(frame_id='map',p_m=[4.,2.,0.])
        self.assertEqual(map_fixes(d,98,69),{'P2':(4.,2.)})
        self.assertEqual(map_fixes(dict(d,stale=True),98,69),{})
        state.update(valid=False)
        self.assertEqual(map_fixes(d,98,69),{})

    def test_perceived_wireframe_projection(self):
        from PySide6.QtWidgets import QApplication
        from PySide6.QtGui import QImage
        from viewer.perceived import PerceivedMap
        os.environ['QT_QPA_PLATFORM']='offscreen'
        app = QApplication.instance() or QApplication([])
        panel = PerceivedMap(98,69)
        panel.resize(460,360)
        views = []
        for mode in ('2D', '3D'):
            panel.mode.setCurrentText(mode)
            panel.present(None)
            panel.grab()
            background = panel.background.toImage().convertToFormat(QImage.Format_RGBA8888)
            rgb = bytes(background.bits())
            self.assertEqual(rgb[0::4],rgb[1::4])
            self.assertEqual(rgb[1::4],rgb[2::4])
            self.assertGreater(len(set(rgb[0::4])),1)
            views.append(rgb)
            panel.present(dict(states=[dict(frame_id='map',valid=True,object_id='P2',
                                            p_m=[36.,23.,0.])]))
            self.assertIn('P2',panel.fixes)
            image = panel.grab().toImage().convertToFormat(QImage.Format_RGBA8888)
            rgb = bytes(image.bits())
            self.assertTrue(any(b-r>100 for r,b in zip(rgb[0::4],rgb[2::4])))
        self.assertTrue(views[0]!=views[1])
        from PySide6.QtCore import Qt, QPoint
        from PySide6.QtTest import QTest
        from unittest.mock import Mock
        panel.show()
        app.processEvents()
        start = panel.azimuth
        QTest.mousePress(panel, Qt.LeftButton, pos=QPoint(80,80))
        QTest.mouseMove(panel, QPoint(120,110))
        QTest.mouseRelease(panel, Qt.LeftButton, pos=QPoint(120,110))
        self.assertNotEqual(panel.azimuth,start)
        wheel = Mock()
        wheel.angleDelta.return_value = QPoint(0,120)
        panel.wheelEvent(wheel)
        self.assertGreater(panel.zoom,1.)
        QTest.mouseDClick(panel, Qt.LeftButton, pos=QPoint(150,160))
        self.assertEqual((panel.zoom,panel.azimuth),(1.,start))
        panel.close()

    def test_automatic_renderer_lifetime(self):
        from queue import Queue
        from unittest.mock import Mock, patch
        from PySide6.QtWidgets import QApplication
        from viewer.hour_view import HourViewer
        from viewer.hour_remote import Location
        os.environ['QT_QPA_PLATFORM']='offscreen'
        app=QApplication.instance() or QApplication([])
        viewer=HourViewer(self.mixed['COL'])
        viewer.show()
        viewer.timer.stop()
        app.processEvents()
        pane=viewer.panes
        pane.available=True
        pane.swap.setEnabled(True)
        sessions=[Mock(results=Queue(),requests=Queue()) for _ in range(3)]
        for session in sessions:
            session.is_alive.return_value=False
        try:
            with patch('viewer.hour_panes.Renderer',side_effect=sessions):
                pane.swap.click()
                sessions[0].start.assert_called_once()
                viewer.seek(2444)
                viewer.controls.buttons['Ground Truth'].click()
                sessions[0].close.assert_called_once()
                self.assertIsNone(pane.renderer)
                sessions[0].is_alive.return_value=True
                viewer.controls.buttons['Ground Truth'].click()
                self.assertIsNone(pane.renderer)
                sessions[0].is_alive.return_value=False
                viewer.advance()
                sessions[1].start.assert_called_once()
                pane.set_location(Location(True,'other'))
                sessions[1].close.assert_called_once()
                sessions[2].start.assert_called_once()
                pane.swap.click()
                sessions[2].close.assert_called_once()
                self.assertIsNone(pane.renderer)
                self.assertEqual(viewer.t,2444)
                self.assertEqual(pane.swap.text(),'Simple')
        finally:
            viewer.close()

    def test_usd_measured_progress(self):
        from unittest.mock import Mock
        from viewer.hour_isaac import open_scene
        ctx, app = Mock(), Mock()
        reports = []
        def start(path, callback):
            self.assertEqual(path, 'test.usda')
            app.update.side_effect = [None, None, None, None]
            def statuses():
                yield '', 0, 0
                yield '', 2, 6
                yield '', 2, 6
                callback(True, '')
                yield '', 6, 6
            ctx.get_stage_loading_status.side_effect = statuses()
            return True
        ctx.open_stage_with_callback.side_effect = start
        open_scene(ctx, app, Path('test.usda'), lambda *args: reports.append(args))
        self.assertEqual(reports, [('Opening USD scene',), ('Loading USD files', 2, 6),
                                   ('Loading USD files', 6, 6)])
        ctx.open_stage_with_callback.side_effect = lambda name, cb: False
        with self.assertRaises(ValueError):
            open_scene(ctx, app, Path('test.usda'), Mock())

    def test_video_identity_and_interfaces(self):
        from viewer.hour_rtc import description, marker, identify, WIDTH, HEIGHT, BAND
        from av import VideoFrame
        sdp = ('c=IN IP4 192.0.2.1\r\n'
               'a=candidate:1 1 udp 1 192.0.2.1 1234 typ host\r\n'
               'a=candidate:2 1 udp 2 192.0.2.2 4567 typ host\r\n')
        self.assertNotIn('192.0.2.1', description(sdp, '192.0.2.2'))
        with self.assertRaises(ValueError):
            description(sdp, '192.0.2.3')
        from viewer.hour_isaac import RTC_SIZES, rtc_size
        for width,height in RTC_SIZES:
            self.assertEqual(rtc_size([width,height]),(width,height))
            decoded = VideoFrame(width,height+BAND,'rgb24')
            decoded.planes[0].update(bytes(width*height*3)+marker(123,width))
            self.assertEqual(identify(decoded.reformat(format='yuv420p')),123)
        for invalid in (None, [0,0], [1920,1080], [1536.,960], [WIDTH]):
            with self.assertRaises(ValueError):
                rtc_size(invalid)
        data = bytes(WIDTH*HEIGHT*3) + marker(987654)
        frame = VideoFrame(WIDTH, HEIGHT+BAND, 'rgb24')
        frame.planes[0].update(data)
        decoded = frame.reformat(format='yuv420p')
        self.assertEqual(identify(decoded), 987654)
        y = decoded.planes[0]
        memoryview(y)[(HEIGHT+BAND//2)*y.line_size + BAND//2] = 255
        self.assertIsNone(identify(decoded))

    def test_camera_stream_during_drag_and_seek(self):
        from collections import deque
        from queue import Queue
        from unittest.mock import Mock, patch
        from PySide6.QtWidgets import QApplication
        from viewer.hour_view import HourViewer
        from viewer.hour_isaac import WIDTH, HEIGHT
        os.environ['QT_QPA_PLATFORM']='offscreen'
        app = QApplication.instance() or QApplication([])
        viewer = HourViewer(self.mixed['COL'])
        viewer.timer.stop()
        pane = viewer.panes
        fake = Mock(requests=Queue(), results=Queue(), video=deque(maxlen=1))
        pixels = bytes(WIDTH * HEIGHT * 3)
        try:
            with patch('viewer.hour_panes.Renderer', return_value=fake):
                pane.available = True
                pane.exchange()
            fake.results.put(('loading', ('Loading USD files', 3, 7)))
            viewer.advance()
            self.assertEqual(pane.video.detail, ('Loading USD files', 3, 7))
            self.assertFalse(pane.video.grab().isNull())
            fake.results.put(('ready', 'WebRTC'))
            viewer.advance()
            first = fake.requests.get_nowait()
            pane.video.focus_on('P2')
            pane.video.changed.emit()
            viewer.advance()
            second = fake.requests.get_nowait()
            self.assertNotEqual(first[2], second[2])
            fake.video.append((*first, pixels, WIDTH*3))
            viewer.advance()
            self.assertEqual(pane.displayed, first[1:])
            viewer.seek(81)
            fake.video.append((*second, pixels, WIDTH*3))
            viewer.advance()
            self.assertIsNone(pane.video.frame)
            after = fake.requests.get_nowait()
            fake.video.append((*after, pixels, WIDTH*3))
            viewer.advance()
            self.assertEqual(pane.displayed[0], 81)
            self.assertTrue(pane.streaming)
            pane.resolution.setCurrentIndex(0)
            self.assertEqual(fake.size, (1024,640))
            fake.video.append((*after, pixels, WIDTH*3))
            viewer.advance()
            self.assertIsNone(pane.displayed)
            resized = fake.requests.get_nowait()
            self.assertEqual(resized[1:],after[1:])
            fake.video.append((*resized, bytes(1024*640*3), 1024*3))
            viewer.advance()
            self.assertEqual(pane.video.frame.size().toTuple(),fake.size)
            viewer.toggle()
            viewer.advance()
            viewer.last_tick -= .1
            viewer.advance()
            self.assertEqual(viewer.t, 81)
            viewer.toggle()
            viewer.advance()
            self.assertFalse(viewer.playing)
            self.assertEqual(viewer.t, 81)
        finally:
            pane.stop()
            viewer.close()

    def test_camera_controls_and_frame_sync(self):
        os.environ['QT_QPA_PLATFORM']='offscreen'
        from queue import Queue
        from unittest.mock import Mock, patch
        from PySide6.QtWidgets import QApplication
        from PySide6.QtTest import QTest
        from PySide6.QtCore import Qt, QBuffer, QIODevice
        from PySide6.QtGui import QPixmap
        from viewer.hour_view import HourViewer
        from viewer.hour_remote import Location
        app=QApplication.instance() or QApplication([])
        viewer=HourViewer(self.mixed['COL'])
        viewer.show()
        viewer.timer.stop()
        app.processEvents()
        pane=viewer.panes
        try:
            self.assertFalse(pane.location.remote)
            with self.assertRaises(ValueError):
                Location(remote=True,host='-invalid').command()
            self.assertIsNone(pane.video.follow)
            viewer.table.selectRow(17)
            viewer.seek(2444)
            app.processEvents()
            QTest.mouseClick(viewer.map,Qt.LeftButton,pos=viewer.map.hits['P2'].toPoint())
            self.assertEqual(pane.video.follow,'P2')
            self.assertEqual(pane.mode.currentIndex(),1)
            self.assertEqual(tuple(pane.video.camera()[:2]),
                             tuple(pose_at(viewer.scene['people']['P2'],viewer.t)[:2]))
            QTest.keyClick(viewer,Qt.Key_Escape)
            self.assertIsNone(pane.video.follow)
            fake=Mock(requests=Queue(),results=Queue())
            with patch('viewer.hour_panes.Renderer',return_value=fake):
                pane.available = True
                pane.exchange()
            self.assertTrue(pane.video.preparing)
            for stage in (1,2,3):
                fake.results.put(('progress',stage))
                viewer.advance()
                self.assertEqual(pane.video.stage,stage)
            fake.results.put(('ready',None))
            viewer.advance()
            self.assertEqual(pane.video.stage,4)
            self.assertEqual(fake.requests.get_nowait()[0],2444)
            before=(viewer.t,viewer.speed.currentData(),viewer.map.focus)
            self.assertIs(pane.large.currentWidget(),pane.video)
            self.assertEqual(pane.swap.text(),'Isaac Sim')
            self.assertEqual(before,(viewer.t,viewer.speed.currentData(),viewer.map.focus))
            viewer.seek(2460.5)
            image=QPixmap(48,36)
            image.fill(Qt.GlobalColor.green)
            buf=QBuffer()
            buf.open(QIODevice.WriteOnly)
            self.assertTrue(image.save(buf,'JPEG'))
            packet=('frame',bytes(buf.data()))
            fake.results.put(packet)
            viewer.advance()
            self.assertIsNone(pane.video.frame)
            self.assertEqual(fake.requests.get_nowait()[0],2460.5)
            fake.results.put(packet)
            viewer.advance()
            self.assertIsNotNone(pane.video.frame)
            self.assertFalse(pane.video.preparing)
            self.assertEqual(pane.video.stage,5)
            viewer.toggle()
            viewer.last_tick-=.2
            viewer.advance()
            self.assertEqual(viewer.t,2460.5)
            next_t=fake.requests.get_nowait()[0]
            # Slow JPEG renders can span multiple timer ticks. Do not enqueue a
            # second advance until the outstanding reply has been consumed.
            viewer.advance()
            viewer.advance()
            self.assertTrue(fake.requests.empty())
            self.assertEqual(pane.pending[0], next_t)
            fake.results.put(packet)
            viewer.advance()
            self.assertEqual(viewer.t,next_t)
            self.assertEqual(viewer.t,pane.displayed[0])
            viewer.toggle()
            fake.results.put(('error','Connection lost'))
            viewer.advance()
            self.assertIsNone(pane.renderer)
            self.assertIs(pane.large.currentWidget(),pane.standard)
            self.assertEqual(pane.swap.text(),"Simple")
            fake.close.assert_called_once()
        finally:
            viewer.close()

    def test_replay_library_and_identity(self):
        from viewer.library import entries, OUTPUTS
        from viewer.hour_remote import recording
        from viewer.hour_isaac import check_recording
        from main import arguments
        self.assertTrue(arguments(['--viewer']).viewer)
        self.assertTrue(arguments(['--check']).check)
        found={path.parent for path,_,_ in entries(OUTPUTS) if path.name=='schedule.json'}
        for policy in ('COL','CTD'):
            folder=OUTPUTS/'a03_people'/policy
            if not (folder/'provenance.json').is_file():
                continue
            if (OUTPUTS/'a3_base/schedule.json').exists():
                self.assertNotIn(folder,found)
            else:
                self.assertIn(folder,found)
            info=recording(folder)
            self.assertEqual(check_recording(OUTPUTS.parent,info),folder/'A03_hour.usda')
            info['hashes']['clip']='wrong'
            with self.assertRaises(ValueError):
                check_recording(OUTPUTS.parent,info)

    def test_source_and_disposition(self):
        dest={r[1]:r[3] for r in self.raw if r[0]=='retrieval'}
        base=build_hour()
        self.assertEqual((summary(base,3600)['completed'],max(e['dropped_s'] for e in base['events']),
                          base['duration_s']),(58,3913,3963))
        for policy,s in self.mixed.items():
            self.assertEqual(len(s['events']),66)
            pool={(r,c) for r in (34,38,42,46,50) for c in range(5,86,6)}
            docks=[(i,j) for v in (-3,-4) for i,row in enumerate(s['grid']) for j,u in enumerate(row) if u==v]
            assigned={}
            for i,e in enumerate(s['events']):
                r=self.raw[i]
                self.assertEqual((e['source_index'],e['cargo'],e['requested_s'],e['dock'],e['leg']),
                                 (i,r[1],r[2],r[3],'in' if r[0]=='delivery' else 'out'))
                slot=e['row'],e['col']
                if e['leg']=='in':
                    self.assertEqual(r[4],dest[r[1]])
                    row,col=docks[(r[3] if policy=='COL' else r[4])-1]
                    def distance(rc):
                        return abs(col-(rc[1]-3))+abs(row-rc[0])+3
                    self.assertIn(slot,pool)
                    self.assertEqual(distance(slot),min(map(distance,pool)))
                    pool.remove(slot)
                    assigned[e['cargo']]=e
                else:
                    prev=assigned[e['cargo']]
                    self.assertEqual((prev['row'],prev['col']),slot)
                    self.assertGreaterEqual(e['start_s'],prev['cleared_s'])
                self.assertLess(e['picked_s'],e['dropped_s'])
            end=summary(s,s['duration_s'])
            self.assertEqual((end['stored'],end['pending'],end['completed']),(42,0,66))

    def test_workers(self):
        for s in self.mixed.values():
            self.assertEqual(len(s['people']),8)
            self.assertEqual(len(s['checks']),66)
            self.assertEqual({e['worker'] for e in s['walks'] if e['role']=='patrol'},{'P7','P8'})
            for e,c in zip(s['events'],s['checks']):
                self.assertEqual((c['source_index'],c['worker'],c['request_s']),
                                 (e['source_index'],e['worker'],e['requested_s']))
                self.assertLessEqual(c['request_s'],c['depart_s'])
                self.assertLess(c['depart_s'],c['arrive_s'])
                self.assertEqual(c['done_s']-c['arrive_s'],12)
                self.assertLessEqual(c['done_s'],e['start_s'])
                x,y,*_=pose_at(s['people'][c['worker']],c['arrive_s'])
                dock=e['from_m'] if e['leg']=='in' else e['to_m']
                self.assertAlmostEqual(abs(x-dock[0]),1.4)
                self.assertAlmostEqual(abs(y-dock[1]),1.65)
            for track in s['people'].values():
                self.assertEqual(track[0][1:3],track[-1][1:3])
                for a,b in zip(track,track[1:]):
                    self.assertLess(a[0],b[0])
                    self.assertLessEqual(abs(b[1]-a[1])+abs(b[2]-a[2]),b[0]-a[0]+1e-8)
            holds=[w for w in s['yields'] if w['kind']=='aisle']
            self.assertTrue(holds)
            for w in holds:
                f=s['tracks'][w['truck']]
                self.assertGreater(w['end_s'],w['begin_s'])
                self.assertEqual(pose_at(f,w['begin_s']),pose_at(f,w['end_s']))

    def test_traffic(self):
        for p,s in self.mixed.items():
            retrieval={e['cargo']:e['picked_s'] for e in s['events'] if e['leg']=='out'}
            stock=[(e['dropped_s'],retrieval.get(e['cargo'],s['duration_s']),e['to_m'])
                   for e in s['events'] if e['leg']=='in']
            for t in range(s['duration_s']):
                trucks=[envelope(pose_at(f,t),pose_at(f,t+1)) for f in s['tracks'].values()]
                for a,b in combinations(trucks,2):
                    self.assertFalse(conflict(a,b),(p,t,a,b))
                boxes=[]
                for k,f in s['people'].items():
                    x,y=pose_at(f,t)[:2]
                    u,v=pose_at(f,t+1)[:2]
                    box=min(x,u)-.55,min(y,v)-.55,max(x,u)+.55,max(y,v)+.55
                    self.assertTrue(1.17<=box[0] and 1.17<=box[1] and box[2]<=96.73 and box[3]<=67.03)
                    for b in trucks+boxes:
                        self.assertFalse(conflict(box,b),(p,t,k,box,b))
                    boxes.append(box)
                for a,b,(x,y) in stock:
                    if a<=t<b:
                        self.assertFalse(any(conflict((x-.5,y-.5,x+.5,y+.5),box) for box in boxes),(p,t,x,y))

    def test_comparison(self):
        for p,s in self.mixed.items():
            self.assertEqual(build_hour(storage=p,traffic='priority'),s)
            prep=build_hour(storage=p,traffic='prep')
            self.assertEqual(prep['checks'],s['checks'])
            self.assertNotEqual(prep['tracks'],s['tracks'])
            self.assertEqual(summary(prep,prep['duration_s'])['completed'],66)

    def test_pedestrian_view_and_clip(self):
        os.environ['QT_QPA_PLATFORM']='offscreen'
        from PySide6.QtWidgets import QApplication
        from viewer.hour_view import HourViewer
        from main import arguments
        app=QApplication.instance() or QApplication([])
        root=Path(__file__).resolve().parents[1]/'outputs'/'a03_people'
        self.assertEqual(arguments(['--a03-people',str(root)]).a03_people,root)
        for policy,s in self.mixed.items():
            folder=root/policy
            if (folder/'schedule.json').is_file():
                self.assertEqual(load_hour(folder),s)
            clip=make_usd(s,folder)
            self.assertEqual(clip.count('Worker.usda@'),8)
            self.assertEqual(clip.count('float xformOp:rotateY.timeSamples'),32)
            viewer=HourViewer(s,folder)
            try:
                viewer.show()
                app.processEvents()
                from PySide6.QtWidgets import QPushButton,QLabel
                removed={'Worker start','Next yield','Yield view'}
                self.assertTrue(removed.isdisjoint(b.text() for b in viewer.findChildren(QPushButton)))
                labels=' '.join(w.text() for w in viewer.findChildren(QLabel))
                for text in ('Click a truck', 'Purple: workers','Dock queue','Source #'):
                    self.assertNotIn(text,labels)
                for w in s['yields']:
                    viewer.seek(w['begin_s'])
                    self.assertEqual(viewer.map.t,w['begin_s'])
                self.assertFalse(viewer.grab().isNull())
                viewer.table.setCurrentCell(-1,-1)
                for i,e in enumerate(s['events']):
                    viewer.table.selectRow(i)
                    self.assertEqual(viewer.t,e['requested_s'])
            finally:
                viewer.close()


if __name__=='__main__':
    unittest.main(verbosity=2)
