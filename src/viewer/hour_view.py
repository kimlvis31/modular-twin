"""Native PySide6 playback of the isolated warehouse schedule, without an experiment runner."""
import os
from pathlib import Path
from time import monotonic

from PySide6.QtCore import Qt, QRectF, QPointF, QSignalBlocker, QTimer, Signal
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                               QComboBox, QSlider, QTableWidget, QTableWidgetItem, QHeaderView,
                               QAbstractItemView, QSplitter)

from environments.warehouse.hour import HOUR, pose_at, status
from environments.warehouse.hour_export import carried_track, load_pose
from viewer.hour_camera import pick
from viewer.hour_panes import Panes
from viewer.perceived import ViewColumn, PanelControls, PerceivedMap
from viewer.sensors import Sensors
from viewer.library import MediaButton

TEXT={'future':'Scheduled','waiting':'Waiting','approach':'Picking up','carrying':'In transit','done':'Done'}
COLORS={'future':'#73858e','waiting':'#bc620a','approach':'#2563ac','carrying':'#005f94','done':'#07836e'}
STYLE="""
QWidget {background:#f3f6f7;color:#183843;font:14px "Segoe UI";}
QLabel#clock {font:bold 17px Consolas;color:#007d71;}
QLabel#total {font:bold 17px Consolas;color:#526d79;}
QPushButton:checked {background:#00796f;color:white;border:1px solid #00796f;}
QPushButton,QComboBox {padding:6px 10px;background:white;border:1px solid #bacdd3;border-radius:5px;}
QPushButton:hover{border-color:#007b71;}
QTableWidget {background:white;alternate-background-color:#f4f9fa;border:1px solid #d2dfe3;
selection-background-color:#c8ebe3;selection-color:#103d42;}
QHeaderView::section {padding:4px;background:#e3ecef;border:0;font-weight:bold;}
QSlider::groove:horizontal {height:6px;background:#d3dee2;}
QSlider::sub-page:horizontal {background:#009182;}
QSlider::handle:horizontal {background:#006f65;width:14px;margin:-4px 0;border-radius:7px;}
"""


def fmt(t):
    t=int(t)
    return f'{t//3600:02}:{t//60%60:02}:{t%60:02}'


class Map(QWidget):
    picked = Signal(str)

    def mouseReleaseEvent(self, event):
        if event.button()==Qt.MouseButton.LeftButton:
            pick(self,event.position())

    def __init__(self,scene):
        super().__init__()
        self.scene=scene
        self.t=0
        self.focus=0
        self.highlight=None
        self.hits={}
        self.tags={}
        self.setMinimumSize(160,100)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.goods={e['cargo']:carried_track(scene,e['cargo']) for e in scene['events'] if e['leg']=='in'}
        # Merge consecutive stacks in the lightweight overview only. USD retains single cells.
        self.blocks=[]
        prev=None
        for r,c,n in sorted(scene.get('stock',[])):
            if prev==(r,c-1,n):
                self.blocks[-1][0]+=.7
                self.blocks[-1][2]+=1.4
            else:
                self.blocks.append([1.4*c+.7,102.9-1.4*r,1.,n])
            prev=(r,c,n)
        self.w=scene.get('width',97.9)
        self.h=scene.get('height',68.2)
        grid=scene.get('grid',[])
        self.floor=QPixmap(16*len(grid[0]),16*len(grid)) if grid else QPixmap(1152,1312)
        self.floor.fill(QColor('#193d49'))
        painter=QPainter(self.floor)
        tones={0:'#d6e3e5',-2:'#aec5ca',-3:'#11988c',-4:'#e78734',-5:'#92afb6'}
        for i,row in enumerate(grid):
            for j,v in enumerate(row):
                if v!=-1:
                    painter.fillRect(16*j,16*i,16,16,QColor(tones[v]))
        if scene.get('racks'):
            painter.fillRect(self.floor.rect(),QColor('#dae6e8'))
            painter.fillRect(49,148,866,517,QColor('#b7d1d7'))
            for x,y,kind in scene['racks']:
                painter.fillRect(QRectF(16*(x-1.83),16*(self.h-y-.76),58.56,24.32),
                                 QColor('#436983' if kind=='Rack' else '#88a9b6'))
        painter.setPen(QColor('#f2fafb'))
        for value,start in ((-3,1),(-4,1 if scene.get("site")=="A02" else 20)):
            for i,row in enumerate(grid):
                for j,k in enumerate(row):
                    if k==value:
                        painter.drawText(QRectF(16*j-6,16*i,28,16),Qt.AlignmentFlag.AlignCenter,str(start))
                        start+=1
        painter.end()
        if scene.get('stock'):
            with QPainter(self.floor) as stock:
                for r,c,n in scene['stock']:
                    stock.fillRect(16*c+1,16*r+1,14,14,QColor('#958978'))

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(),QColor('#193d49'))
        scale=min((self.width()-16)/self.w,(self.height()-20)/self.h)
        p.translate((self.width()-self.w*scale)/2,(self.height()-self.h*scale)/2)
        p.scale(scale,scale)
        p.drawPixmap(QRectF(0,0,self.w,self.h),self.floor,QRectF(self.floor.rect()))
        job=self.scene['events'][self.focus]
        track=self.scene['tracks'].get(job['truck']) or self.scene['people'][job['truck']]
        p.setPen(QPen(QColor('#1172ae'),.23,Qt.PenStyle.DashLine))
        line=[QPointF(x,self.h-y) for t,x,y,_,_ in track if job['start_s']<=t<=job['dropped_s']]
        for a,b in zip(line,line[1:]):
            p.drawLine(a,b)
        p.setPen(QPen(QColor('#0a6887'),.23))
        for x,y in [job['from_m'],job['to_m']]:
            p.drawEllipse(QPointF(x,self.h-y),1.03,1.03)
        if job['leg']=='pick':
            for item in self.scene['picks']:
                if item['wave']==job['wave']:
                    color='#08816a' if self.t>=item['done_s'] else '#cb6410'
                    p.fillRect(QRectF(item['x_m']-.33,self.h-item['y_m']-.33,.66,.66),QColor(color))
        for k,keys in self.goods.items():
            a=load_pose(keys,self.t)
            if a is None:
                continue
            x,y,z,angle=a
            p.save()
            p.translate(x,self.h-y)
            p.rotate(-angle)
            p.fillRect(QRectF(-.5,-.48,1,.96),QColor('#b8591b' if not z else '#ff9328'))
            if k==job['cargo']:
                p.setPen(QPen(QColor('#0c5d8f'),.18))
                p.drawEllipse(QPointF(),.91,.91)
            p.restore()
        for k,frames in self.scene.get('people',{}).items():
            x,y,yaw,_=pose_at(frames,self.t)
            self.hits[k]=p.transform().map(QPointF(x,self.h-y))
            p.save()
            p.translate(x,self.h-y)
            p.scale(1/scale,1/scale)
            selected=k==(self.highlight or job.get('worker',job['truck']))
            color=QColor('#a01760' if selected else '#7434a0')
            p.setBrush(color)
            p.setPen(QPen(QColor('#ffffff'),1.5))
            p.drawEllipse(QPointF(),7 if selected else 5,7 if selected else 5)
            p.save()
            p.rotate(-yaw)
            p.setPen(QPen(color,2))
            p.drawLine(6,0,11,0)
            p.restore()
            p.setPen(QColor('#502068'))
            tag=QRectF(-44 if x>86 else 12,-9,32,18)
            self.tags[k]=p.transform().mapRect(tag)
            p.drawText(tag,Qt.AlignmentFlag.AlignCenter,k)
            p.restore()
        for k,frames in self.scene['tracks'].items():
            x,y,angle,h=pose_at(frames,self.t)
            self.hits[k]=p.transform().map(QPointF(x,self.h-y))
            p.save()
            p.translate(x,self.h-y)
            p.rotate(-angle)
            p.fillRect(QRectF(-1.17,-.575,2.28,1.15),QColor('#163c4d'))
            p.fillRect(QRectF(-1,-.45,1.68,.9),QColor('#ffc839'))
            for ax,ay,_ in self.scene.get('anchors_m',()):
                p.fillRect(QRectF(ax-.07,-ay-.07,.14,.14),QColor('#00cfe2'))
            for offset in (-.245,.245):
                p.fillRect(QRectF(1.1,offset-.06,1.14,.12),QColor('#26424c'))
            p.restore()
            p.save()
            p.translate(x,self.h-y)
            p.scale(1/scale,1/scale)
            if y>self.h-4.2:
                p.translate(0,42)
            color=QColor('#c34b14' if k==self.highlight else '#006a93' if k==job['truck'] else '#173b4b')
            self.tags[k]=p.transform().mapRect(QRectF(-13,-29,26,16))
            p.fillRect(QRectF(-13,-29,26,16),color)
            p.setPen(QColor('white'))
            p.drawText(QRectF(-13,-30,26,17),Qt.AlignmentFlag.AlignCenter,k)
            p.restore()
        p.end()


class HourViewer(QWidget):
    def __init__(self,scene,folder=None,run=None):
        super().__init__()
        # Qt's offscreen backend can start without any system fonts.
        if not QFontDatabase.families() and 'WINDIR' in os.environ:
            fonts=Path(os.environ['WINDIR'])/'Fonts'
            for file in ('malgun.ttf','malgunbd.ttf','consolab.ttf','segoeuib.ttf'):
                QFontDatabase.addApplicationFont(str(fonts/file))
        self.site=scene.get('site','A03')
        self.setWindowTitle(f'Modular Twin  /  {self.site} Warehouse replay')
        area=self.screen().availableGeometry()
        self.resize(min(1400,max(1060,area.width()-60)),min(880,max(640,area.height()-80)))
        self.setStyleSheet(STYLE)
        self.scene=scene
        self.run = run
        self.has_links = bool(run and run['summary']['runs'])
        self.begin = run['config']['start_s'] if run else 0
        self.rate = run['config']['rate_hz'] if run else 10
        self.duration = self.begin + len(run['frames'])/self.rate if run else scene['duration_s']
        self.partial = bool(run and run['summary'].get('partial'))
        if self.partial and not run['config'].get('interactive'):
            self.duration = self.begin + run['config']['seconds']
        self.reading_key = None
        self.events=scene['events']
        self.playing=False
        self.t=0.
        self.last_second=None
        self.last_boundary=False
        main=QVBoxLayout(self)
        main.setSpacing(7)
        main.setContentsMargins(16,10,16,12)
        self.description='A03   /   4 forklifts   ·   54 inbound   ·   12 outbound'
        if self.site=='A02':
            self.description='A02   /   Paper   ·   180 inbound   ·   3 forklifts   ·   3 walkers'
        elif self.site=='A05':
            self.description='A05   /   Footwear   ·   8 pickers   ·   50 waves   ·   12 unmapped lines'
        elif scene.get('people'):
            policy='Inbound storage' if scene['storage']=='COL' else 'Outbound storage'
            self.description=f"{policy}   ·   4 forklifts   ·   8 workers   ·   66 jobs"
        if 'supplemental' in scene:
            self.description = f"{folder.name if folder else self.site}   /   4 forklifts   ·   50 workers"
        self.controls = PanelControls(main)
        if run:
            subject = f"A03 People   /   {scene['storage']}" if scene.get('storage') else self.site
            subject = run['config'].get('schedule_id',subject)
            self.description = f"{subject}   /   {run['mode'].upper()}"
            if self.partial and run["config"].get("interactive"):
                self.description += "   /   Interrupted (committed steps only)"
            if self.partial and not run["config"].get("interactive"):
                self.description += "   /   Incomplete UWB data"
                self.timer_progress = QTimer(self)
                self.timer_progress.timeout.connect(self.refresh_progress)
                self.timer_progress.start(2000)
        if self.has_links:
            device = run['config'].get('device')
            if device:
                self.description += f"   /   {device['model']} Ch {device['channel']}"
            self.condition = QComboBox()
            self.condition.setAccessibleName('Experiment condition')
            for key in run['summary']['runs']:
                self.condition.addItem(key.replace('/', ' / '),key)
            self.controls.addWidget(self.condition)
            self.pair = QComboBox()
            self.pair.setAccessibleName('Perceived link')
            actor_labels = {v:k for k,v in run['scene']['actor_ids'].items()}
            modules = run['scene']['radio_scene'].get('modules',{})
            def link_label(name):
                info = modules.get(name)
                if not info:
                    return actor_labels.get(name,name)
                body = info['device']
                text = actor_labels.get(body,body)
                return text if name == body else f"{text} / {info['name']}"
            self.link_label = link_label
            self.pair_keys = ()
            self.controls.addWidget(self.pair)
        self.map = Map(scene)
        self.panes = Panes(self, self.controls, Path(folder) if folder else None)
        self.perceived = PerceivedMap(self.map.w, self.map.h, grid=scene.get('grid', ()),
                                       racks=scene.get('racks', ()))
        self.split = QSplitter()
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(7)
        self.views = ViewColumn(self.split)
        self.views.addWidget(self.panes.large)
        self.views.addWidget(self.perceived)
        self.table=QTableWidget(len(self.events),6)
        self.table.setHorizontalHeaderLabels(['Request','Type','Cargo','Dock','Truck','Status'])
        if self.site=='A05':
            self.table.setHorizontalHeaderLabels(['Release','Wave','Lines','Skip','Picker','Status'])
        if self.site=='A02':
            self.table.setHorizontalHeaderLabels(['Request','SKU','Load','Dock','Truck','Status'])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5,QHeaderView.ResizeMode.ResizeToContents)
        for i,e in enumerate(self.events):
            if self.site=='A05':
                labels=(fmt(e['requested_s']),e['wave'],e['mapped'],e['missing'],e['truck'],'')
            else:
                labels=(fmt(e['requested_s']),e.get('sku','Inbound' if e['leg']=='in' else 'Outbound'),e['cargo'],e['dock'],e['truck'],'')
            for j,label in enumerate(labels):
                item=QTableWidgetItem(str(label))
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(i,j,item)
        for col in (1,2,3,4):
            self.table.horizontalHeader().setSectionResizeMode(col,QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setMinimumWidth(250)
        self.split.addWidget(self.table)
        main.addWidget(self.split, 1)
        self.sensors = Sensors(run if self.has_links else None)
        if not self.has_links:
            if not scene.get('tracks'):
                reason = 'No forklift to report tag readings'
            elif not scene.get('people'):
                reason = 'No worker tags in this schedule'
            else:
                reason = 'Motion only. Select a MATLAB recording to inspect sensor data.'
            self.sensors.empty.setText(reason)
            self.sensors.no_data = reason
            self.perceived.detail = reason
        self.split.addWidget(self.sensors)
        self.split.setSizes([790,460,390])
        self.views.bind(self.controls, self.panes.set_visible, self.perceived, self.table, self.sensors,
                        perceived=bool(run))
        if run:
            self.controls.buttons['Sensors'].setChecked(True)
        if self.has_links:
            self.condition.currentIndexChanged.connect(self.show_readings)
            self.pair.currentIndexChanged.connect(self.show_readings)
            self.controls.buttons['Perceived'].toggled.connect(self.pair.setVisible)
        self.slider=QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0,round((self.duration-self.begin)*self.rate))
        self.slider.valueChanged.connect(lambda v:self.seek(self.begin+v/self.rate))
        timeline=QHBoxLayout()
        timeline.setSpacing(10)
        timeline.setContentsMargins(0,4,0,0)
        self.play=MediaButton('Play',self.toggle)
        self.stop=MediaButton('Stop',lambda:self.seek(0))
        timeline.addWidget(self.play)
        timeline.addWidget(self.stop)
        self.speed=QComboBox()
        for speed in (1,5,15,30,60,120,300):
            self.speed.addItem(str(speed)+'×',speed)
        self.speed.setCurrentIndex(0 if run else 3)
        timeline.addWidget(self.speed)
        timeline.addSpacing(6)
        timeline.addWidget(self.slider,1)
        timeline.addSpacing(6)
        self.clock=QLabel()
        self.clock.setObjectName('clock')
        self.total=QLabel(fmt(self.duration) + (".000" if run else ""))
        self.total.setObjectName('total')
        slash=QLabel('/')
        slash.setObjectName('total')
        times=QHBoxLayout()
        times.setSpacing(8)
        for item in (self.clock,slash,self.total):
            times.addWidget(item)
        timeline.addLayout(times)
        main.addLayout(timeline)
        self.table.currentCellChanged.connect(self.select)
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.advance)
        if self.run:
            focus = max((i for i,e in enumerate(self.events) if e['requested_s'] <= self.begin),default=0)
            self.table.selectRow(focus)
        elif self.site=='A03':
            self.table.selectRow(0)
        else:
            self.table.setCurrentCell(-1,-1)
            self.table.cellClicked.connect(self.select)
        self.seek(0)
        self.timer.start(33)

    def refresh_progress(self):
        frames = self.run['frames']
        last = frames.db.execute('SELECT max(k) FROM steps').fetchone()[0]
        if last is not None and last+1 > len(frames):
            frames.count = last+1
            self.reading_key = None
            self.show_readings()
        if len(frames) == round((self.duration-self.begin)*self.rate):
            self.timer_progress.stop()

    def show_readings(self):
        index = min(round((self.duration-self.begin)*self.rate)-1, int((self.t-self.begin)*self.rate+1e-8))
        if self.partial and index >= len(self.run['frames']):
            self.reading_key = None
            stamp = fmt(int(len(self.run['frames'])/self.rate))
            self.sensors.present(None, f'MATLAB recording available through {stamp}')
            self.perceived.present(None)
            self.perceived.detail = 'No recorded observations at this time'
            return
        condition = self.condition.currentData()
        link = self.pair.currentIndex()
        key = index, condition, link
        if key == self.reading_key:
            return
        frame = self.run['frames'][index]
        decisions = frame['results'][condition]['decisions']
        # Reports arrive asynchronously, so a link's row can change between frames.
        pairs = tuple(tuple(item['pair']) for item in decisions)
        if pairs != self.pair_keys:
            previous = self.pair_keys[link] if link >= 0 else None
            with QSignalBlocker(self.pair):
                self.pair.clear()
                self.pair.addItems([' ↔ '.join(map(self.link_label, pair)) for pair in pairs])
                if previous in pairs:
                    self.pair.setCurrentIndex(pairs.index(previous))
            self.pair_keys = pairs
            link = self.pair.currentIndex()
        selected = decisions[link] if link >= 0 else None
        self.sensors.present(index, condition, decisions)
        self.perceived.present(selected, decisions)
        self.reading_key = index, condition, link
        if selected is None:
            return
        value = selected['range_m']
        distance = f'{value:.3f} m' if value is not None else 'No current range'
        self.perceived.detail = f"{distance}   ·   Risk {selected['risk']}   ·   {self.perceived.detail}"

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.panes.reset_view()
        else:
            super().keyPressEvent(event)

    def closeEvent(self,event):
        self.timer.stop()
        if hasattr(self,'timer_progress'):
            self.timer_progress.stop()
        self.panes.stop()
        if self.run:
            self.run['frames'].close()
        super().closeEvent(event)

    def select(self,row,*_):
        if row<0: return
        self.map.highlight=None
        self.map.focus=row
        e=self.events[row]
        stamp=e['picked_s']+1 if self.site=='A05' else (e['picked_s']+e['dropped_s'])/2
        self.seek(e['requested_s'] if self.site=='A03' else stamp)

    def toggle(self):
        if self.t>=self.duration:
            self.seek(0)
        self.panes.reset_stream()
        self.playing=not self.playing
        self.last_tick=monotonic()
        self.play.set_action('Pause' if self.playing else 'Play')

    def advance(self):
        if not self.panes.tick():
            return
        if not self.playing: return
        now=monotonic()
        t=self.t+(now-self.last_tick)*self.speed.currentData()
        self.last_tick=now
        # Stop on the original demand boundary once, even at high playback speed.
        boundary=not self.run and self.t<HOUR<=t
        target=HOUR if boundary else min(t,self.duration)
        if self.panes.renderer:
            self.panes.request(target,advance=True)
        else:
            self.seek(target,pause=boundary or t>=self.duration)

    def seek(self,t,pause=True,rendered=False):
        if pause and self.playing:
            self.playing=False
            self.play.set_action('Play')
        self.t = t = min(self.duration,max(self.begin,t))
        if self.has_links:
            self.show_readings()
        self.slider.blockSignals(True)
        self.slider.setValue(int((t-self.begin)*self.rate+1e-8) if self.run else round(10*t))
        self.slider.blockSignals(False)
        self.map.t=t
        self.map.update()
        self.panes.model.update()
        if not rendered and self.panes.renderer:
            self.panes.reset_stream()
            self.panes.video.frame=None
            self.panes.video.message='Seeking…' if self.panes.ready else 'Starting Isaac Sim…'
            self.panes.video.update()
            self.panes.invalidate()
        if self.run:
            self.clock.setText(f"{fmt(t)}.{int((t%1)*1000+1e-6):03d}")
        if int(t)==self.last_second and self.last_boundary==(t==HOUR):
            return
        self.last_boundary=t==HOUR
        self.last_second=int(t)
        if not self.run:
            self.clock.setText(fmt(t))
        for i,e in enumerate(self.events):
            state=status(e,t)
            cell=self.table.item(i,5)
            label=TEXT[state]
            if self.site=='A05':
                label={'approach':'Walking','carrying':'Picking','done':'Partial' if e['missing'] else 'Done'}.get(state,label)
            cell.setText(label)
            cell.setForeground(QColor(COLORS[state]))


def show(scene,folder=None):
    from viewer.library import show as show_window
    path=Path(folder)/'schedule.json' if folder else None
    show_window(lambda: HourViewer(scene,folder), path)
