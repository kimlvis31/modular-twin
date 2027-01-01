"""Native Qt replay of committed warehouse frames. No browser or simulator required."""
from base64 import b64decode
from binascii import Error as Base64Error
from bisect import bisect_right
import json
import math
from pathlib import Path
from time import monotonic

from PySide6.QtCore import Qt, QRectF, QPointF, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QMessageBox, QPlainTextEdit, QPushButton, QSlider,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, QSplitter,
)

from environments.warehouse.routes import Timeline
from viewer.library import MediaButton
from viewer.perceived import ViewColumn, PanelControls, PerceivedMap
from viewer.sensors import Sensors

STYLE = """
QWidget {color:#173744;background:#f1f5f6;font:14px "Segoe UI";}
QLabel {background:transparent;}
QLabel#brand {background:#102e3c;color:white;padding:13px 24px;font:bold 17px "Segoe UI";}
QLabel#title {font-size:21px;font-weight:bold;}
QLabel#head {font-size:16px;font-weight:bold;}
QLabel#value {font:bold 21px "Segoe UI";}
QLabel#muted {color:#55727e;font-size:13px;}
QFrame#card {background:white;border:1px solid #dae4e8;border-radius:11px;}
QPushButton,QComboBox {background:white;border:1px solid #cbdadf;border-radius:6px;padding:7px 11px;}
QPushButton:hover {border-color:#007961;}
QPushButton:checked,QPushButton#primary {background:#007961;color:white;border-color:#007961;}
QPushButton:disabled {color:#98aab2;background:#eff3f5;}
QComboBox QAbstractItemView {background:white;selection-background-color:#007961;selection-color:white;}
QSlider {background:transparent;min-height:20px;}
QSlider::groove:horizontal {height:5px;background:#dce6eb;border-radius:2px;}
QSlider::sub-page:horizontal {background:#007961;border-radius:2px;}
QSlider::handle:horizontal {width:14px;margin:-5px 0;background:#007961;border-radius:7px;}
QTableWidget {background:white;border:0;selection-background-color:#d7eeea;selection-color:#103641;}
QHeaderView::section {background:#edf4f6;color:#476675;border:none;padding:4px;font-size:13px;}
QPlainTextEdit {background:white;font:14px Consolas;}
"""


def label(text, style=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.PlainText)
    widget.setObjectName(style)
    return widget


def row(layout, *items):
    line = QHBoxLayout()
    line.setSpacing(8)
    for item in items:
        if item is None:
            line.addStretch()
        else:
            line.addWidget(item)
    layout.addLayout(line)
    return line


def card(layout, stretch=0):
    frame = QFrame()
    frame.setObjectName("card")
    if isinstance(layout,QSplitter):
        layout.addWidget(frame)
        frame.setMinimumWidth(235)
    else:
        layout.addWidget(frame, stretch)
    box = QVBoxLayout(frame)
    box.setContentsMargins(12, 8, 12, 8)
    box.setSpacing(5)
    return box


def table(layout, columns, values):
    widget = QTableWidget(len(values),len(columns))
    widget.setHorizontalHeaderLabels(columns)
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    widget.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeToContents)
    widget.verticalHeader().hide()
    widget.verticalHeader().setDefaultSectionSize(26)
    widget.setEditTriggers(QTableWidget.NoEditTriggers)
    widget.setSelectionBehavior(QTableWidget.SelectRows)
    widget.setShowGrid(False)
    for i, fields in enumerate(values):
        for j, field in enumerate(fields):
            widget.setItem(i,j,QTableWidgetItem(str(field)))
    layout.addWidget(widget)
    return widget


def actor(name):
    return name.replace("forklift","Forklift ").replace("worker","Worker ")


class Viewport(QWidget):
    def __init__(self, data):
        super().__init__()
        self.setMinimumSize(210,150)
        self.image = self.image_key = None
        self.zoom = False
        self.scene = data["scene"]
        self.screens = data["config"]["screens"]
        self.paths = {key:QPolygonF([QPointF(x,y) for _,x,y in track])
                      for key,track in self.scene["tracks"].items()}
        # Rasterize the static warehouse just once, independent of the replay clock.
        self.floor = QImage(890,620,QImage.Format_RGB32)
        self.floor.fill(QColor("#274658"))
        colors = {-1:"#628090",-3:"#3ddeb0",-4:"#faad56",0:"#476778"}
        with QPainter(self.floor) as painter:
            for y,line in enumerate(self.scene["grid"]):
                for x,value in enumerate(line):
                    if value in colors:
                        size = 9 if value==0 else 10
                        painter.fillRect(x*10,y*10,size,size,QColor(colors[value]))
            for x,y,_,r,t,_ in self.screens:
                painter.fillRect(QRectF(x/0.11,(68.2-t)/0.11,(r-x)/0.11,(t-y)/0.11),
                                 QColor("#aac092a9"))

        self.floor = self.floor.flipped(Qt.Vertical)

    def present(self, frame, points, cargo, decision, zoom, video):
        self.points, self.cargo, self.decision, self.zoom = points, cargo, decision, zoom
        key = frame["k"] if video else None
        if self.image_key != key:
            self.image_key, self.image = key, None
            if video:
                try:
                    image = QImage.fromData(b64decode(frame["jpeg"],validate=True),"JPEG")
                    if not image.isNull():
                        self.image = image
                except (Base64Error,ValueError,TypeError):
                    pass
        self.update()
        return self.image is not None

    def paintEvent(self, event):
        with QPainter(self) as g:
            g.fillRect(self.rect(),QColor("#142f3e"))
            w,h = self.width(),self.height()
            if self.image is not None:
                g.setRenderHint(QPainter.SmoothPixmapTransform)
                size = self.image.size().scaled(self.size(),Qt.KeepAspectRatio)
                box = QRectF(0,0,size.width(),size.height())
                box.moveCenter(QPointF(w/2,h/2))
                g.drawImage(box,self.image)
                return
            a,b = (self.points[k] for k in self.decision["pair"])
            s = min((w-32)/97.9,(h-32)/68.2)*(3.7 if self.zoom else 1)
            x,y = a[:2] if self.zoom else (48.95,34.1)
            g.translate(w/2-x*s,h/2+y*s)
            g.scale(s,-s)
            g.drawImage(QRectF(0,0,97.9,68.2),self.floor)
            g.setRenderHint(QPainter.Antialiasing)
            for key, path in self.paths.items():
                col = "#8871d5fa" if key.startswith("worker") else "#88ffa850"
                g.setPen(QPen(QColor(col),1.6/s,Qt.DashLine))
                g.drawPolyline(path)
            for owner,cx,cy in self.cargo.values():
                if owner in self.points:
                    cx,cy = self.points[owner][:2]
                if owner not in ("hidden","shipped"):
                    g.fillRect(QRectF(cx-.5,cy-.5,1,1),QColor("#d6adff"))
            if self.decision.get("risk"):
                color = "#ff765e" if self.decision["risk"]=="high" else "#c1f4da"
                g.setPen(QPen(QColor(color),2/s,Qt.DashLine))
                g.drawLine(QPointF(*a[:2]),QPointF(*b[:2]))
            g.resetTransform()
            labels = []
            for name,pos in self.points.items():
                truck = name.startswith("forklift")
                px,py = w/2+(pos[0]-x)*s,h/2-(pos[1]-y)*s
                g.setBrush(QColor("#ffb459" if truck else "#63dcff"))
                g.setPen(QPen(QColor("#102938"),2))
                if truck:
                    g.drawRect(QRectF(px-8,py-6,16,12))
                else:
                    g.drawEllipse(QPointF(px,py),6,6)
                if not (0<=px<=w and 0<=py<=h):
                    continue
                width = g.fontMetrics().horizontalAdvance(actor(name))+12
                tx = px-width-11 if truck else px+11
                box = QRectF(max(2,min(w-width-2,tx)),max(2,min(h-24,py-11)),width,22)
                while any(box.intersects(other) for other,_ in labels):
                    box.translate(0,23 if py<h/2 else -23)
                labels.append((box,actor(name)))
            for box,text in labels:
                g.fillRect(box,QColor("#da102938"))
                g.setPen(QColor("white"))
                g.drawText(box,Qt.AlignCenter,text)


class History(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(50)

    def paintEvent(self,event):
        with QPainter(self) as g:
            w,h = self.width(),self.height()
            g.fillRect(self.rect(),QColor("#f1f7f8"))
            g.setRenderHint(QPainter.Antialiasing)
            step = (w-2)/max(1,len(self.values)-1)
            g.setPen(QPen(QColor("#007961"),2))
            points = [QPointF(1+i*step,h-5-v*(h-10)/self.maximum)
                      for i,v in enumerate(self.values) if v is not None]
            if points:
                g.drawPolyline(QPolygonF(points))
            if self.index is not None:
                g.setPen(QPen(QColor("#ba652f"),2))
                x = round(1+self.index*step)
                g.drawLine(x,0,x,h)


class Viewer(QWidget):
    def __init__(self,data):
        super().__init__()
        self.setWindowTitle("Modular Twin  ·  A03 Experiment replay")
        self.setStyleSheet(STYLE)
        area = self.screen().availableGeometry()
        self.resize(min(1280,area.width()-32),min(840,area.height()-56))
        self.data = data
        self.frames = data["frames"]
        self.journal = hasattr(self.frames,"history")
        self.times = ([data["config"]["start_s"] + k/data["config"]["rate_hz"]
                       for k in range(len(self.frames))] if self.journal else [f["t"] for f in self.frames])
        self.timeline = Timeline(data["scene"])
        self.events = data["scene"]["events"]
        self.runs = data["summary"]["runs"]
        self.position = 0.
        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.advance)
        self.rates = [.25,.5,1,2,4,8]
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0,0,0,0)
        self.description = 'A03   /   ' + data['mode'].upper()
        body = QVBoxLayout()
        outer.addLayout(body)
        body.setContentsMargins(20,6,20,15)
        body.setSpacing(7)
        self.condition = QComboBox()
        for key in self.runs:
            self.condition.addItem("Seed "+key.replace("/","   ·   "),key)
        self.condition.setCurrentIndex(len(self.runs)-1)
        edit = QPushButton("Edit scenario")
        edit.clicked.connect(self.edit)
        self.controls = PanelControls(body)
        self.controls.addStretch()
        self.controls.addWidget(self.condition)
        self.controls.addWidget(edit)
        self.split = center = QSplitter()
        center.setChildrenCollapsible(False)
        center.setHandleWidth(7)
        body.addWidget(center,1)
        self.views = ViewColumn(center)
        left = card(self.views,3)
        self.flat = QPushButton("2D map")
        self.render = QPushButton("Isaac Sim")
        self.zoom = QPushButton("Zoom to truck")
        self.whole = QPushButton("Full plan")
        for btn in (self.flat,self.render,self.zoom,self.whole):
            btn.setCheckable(True)
        self.flat.setChecked(True)
        self.video = False
        self.has_camera = not self.journal and any(f.get("jpeg") for f in self.frames)
        self.render.setToolTip("Forklift 1 tracking camera" if self.has_camera else "This run has no camera footage")
        self.flat.clicked.connect(lambda: self.select_view(False))
        self.render.clicked.connect(lambda: self.select_view(True))
        self.zoom.clicked.connect(self.refresh)
        self.whole.clicked.connect(self.scope)
        row(left,self.flat,self.render,None,self.zoom,self.whole)
        self.viewport = Viewport(data)
        left.addWidget(self.viewport,1)
        self.perceived = PerceivedMap(97.9,68.2,grid=data['scene']['grid'],
                                       screens=data['config']['screens'])
        self.play = MediaButton('Play', self.toggle)
        self.stop = MediaButton('Stop', lambda: self.seek(0))
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0,len(self.frames)-1)
        self.slider.valueChanged.connect(self.seek)
        self.time = label("","head")
        self.time.setStyleSheet("font:bold 17px Consolas")
        self.speed = QComboBox()
        self.speed.addItems([f"{x:g}×" for x in self.rates])
        self.speed.setCurrentIndex(2)

        self.caption = label("","muted")
        self.caption.setWordWrap(True)
        left.addWidget(self.caption)
        perception = card(self.views,2)
        info = QHBoxLayout()
        perception.addLayout(info)
        info.addWidget(self.perceived, 1)
        right = QVBoxLayout()
        info.addLayout(right)
        self.risk = label("","head")
        self.freshness = label("","muted")
        row(right,label("Perceived","head"),None,self.risk)
        self.pair = QComboBox()
        for d in self.frames[0]["results"][self.condition.currentData()]["decisions"]:
            self.pair.addItem("   ↔   ".join(map(actor,d["pair"])))
        right.addWidget(self.pair)
        self.metrics = [label('', 'value') for _ in range(4)]
        row(right,label('Latest range','muted'),None,self.metrics[0])
        right.addWidget(self.freshness)
        row(left,label('Center distance','muted'),None,self.metrics[1])
        bottom = card(center,1)
        line = QVBoxLayout()
        bottom.addLayout(line)
        totals = QVBoxLayout()
        line.addLayout(totals,1)
        log = QVBoxLayout()
        line.addLayout(log,3)
        row(totals,label('Delivered / attempts','muted'),None,self.metrics[2])
        row(totals,label('Energy','muted'),None,self.metrics[3])
        self.scale = label("","muted")
        history_label = label("Range history","head")
        row(right,history_label,None,self.scale)
        self.history = History()
        right.addWidget(self.history)
        self.stats = table(totals,["Mode","Sent","Collisions","Retries","Delivered"],
                           [[k.replace("adaptive","Adaptive").replace("fixed","Fixed"),r["attempts"],r["collision"],r["retries"],r["delivered"]]
                            for k,r in self.runs.items()])
        self.stats.setMinimumWidth(180)
        self.stats.horizontalHeader().setSectionResizeMode(0,QHeaderView.Fixed)
        self.stats.setColumnWidth(0,95)
        for column in range(1, 5):
            self.stats.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeToContents)
        self.stats.setMinimumHeight(85)
        self.stats.cellClicked.connect(lambda i,j:self.condition.setCurrentIndex(i))

        self.status = label("","muted")
        row(log,label("Log","head"),None,self.status)
        self.status.setToolTip(data["summary"]["run_id"])
        self.orders = table(log,["Cargo","Job","Dock","Truck","Request (s)","Pickup (s)","Drop-off (s)","Status"],
                            [[e["cargo"],"Inbound" if e["leg"]=="in" else "Outbound",e["dock"],actor(e["truck"]),
                              e["requested_s"],e["picked_s"],e["dropped_s"],""] for e in self.events])
        self.orders.setMinimumHeight(72)
        self.sensors = Sensors(data)
        self.orders.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.orders.horizontalHeader().setStretchLastSection(True)
        center.addWidget(self.sensors)
        center.setSizes([710,430,360])
        self.views.bind(self.controls, left.parentWidget(), perception.parentWidget(), bottom.parentWidget(), self.sensors)
        row(body,self.play,self.stop,self.speed,self.slider,self.time).setStretch(3,1)
        self.condition.currentIndexChanged.connect(self.change_series)
        self.pair.currentIndexChanged.connect(self.change_series)
        self.change_series()

    def change_series(self):
        key = self.condition.currentData()
        n = self.pair.currentIndex()
        self.stats.selectRow(self.condition.currentIndex())
        self.series = [] if self.journal else [f["results"][key]["decisions"][n]["range_m"] for f in self.frames]
        self.refresh()

    def select_view(self, video):
        self.video = video
        self.refresh()

    def pause(self):
        self.timer.stop()
        self.play.set_action('Play')

    def toggle(self):
        if self.timer.isActive():
            return self.pause()
        if self.slider.value()==self.slider.maximum():
            self.seek(0)
        self.last = monotonic()
        self.timer.start()
        self.play.set_action('Pause')

    def advance(self):
        now = monotonic()
        self.position += (now-self.last)*self.rates[self.speed.currentIndex()]
        self.last = now
        if self.whole.isChecked():
            index = min(int(self.position),self.slider.maximum())
        else:
            index = bisect_right(self.times,self.times[0]+self.position)-1
        if index!=self.slider.value():
            self.slider.blockSignals(True)
            self.slider.setValue(index)
            self.slider.blockSignals(False)
            self.refresh()
        if index>=self.slider.maximum():
            self.pause()

    def seek(self,index):
        self.pause()
        self.position = index if self.whole.isChecked() else self.times[index]-self.times[0]
        if index!=self.slider.value():
            self.slider.setValue(index)
        else:
            self.refresh()

    def scope(self):
        full = self.whole.isChecked()
        self.whole.setText("Recorded run" if full else "Full plan")
        self.slider.setMaximum(math.ceil(self.data["scene"]["duration_s"]) if full else len(self.frames)-1)
        self.seek(0)

    def refresh(self):
        full = self.whole.isChecked()
        index = self.slider.value()
        frame = self.frames[0 if full else index]
        t = index if full else frame["t"]
        key = self.condition.currentData()
        decision = frame["results"][key]["decisions"][self.pair.currentIndex()]
        if full:
            points = {k:self.timeline.at(k,t)[0] for k in self.data["scene"]["tracks"]}
            cargo = self.timeline.cargo(t)
            decision = dict(pair=decision["pair"])
        else:
            points = {p["body_id"]:p["p_m"] for p in frame["poses"]}
            cargo = frame["cargo"]
        self.perceived.present(None if full else decision,
                               None if full else frame["results"][key]["decisions"])
        self.sensors.present(None if full else index, key, frame["results"][key]["decisions"])
        self.render.setEnabled(not full and bool(frame.get("jpeg")))
        video = self.video and self.render.isEnabled()
        shown = self.viewport.present(frame,points,cargo,decision,self.zoom.isChecked(),video)
        self.render.setChecked(shown)
        self.flat.setChecked(not shown)
        self.zoom.setEnabled(not shown)
        self.zoom.setText("Full map" if self.zoom.isChecked() else "Zoom to truck")
        elapsed = t if full else t-self.times[0]
        duration = self.slider.maximum() if full else self.times[-1]-self.times[0]
        self.time.setText(f"{elapsed:.2f} / {duration:.2f} s")
        if full:
            caption = "Full plan  ·  Interpolated routes without measurements"
        elif shown:
            caption = "Isaac Sim   /   Forklift 1 tracking camera"
        elif video:
            caption = "Video unavailable. Showing the 2D map."
        else:
            caption = "Orange: forklifts    Blue: workers    Purple: cargo    Dashed: planned routes"
        self.caption.setText(caption)
        r = self.runs[key]
        a,b = (points[k] for k in decision["pair"])
        value = decision.get("range_m")
        values = ["—" if value is None else f"{value:.2f} m",f"{math.dist(a,b):.2f} m",
                  f"{r['delivered']} / {r['attempts']}",f"{sum(r['energy_mj'].values()):.2f} mJ"]
        for cell,text in zip(self.metrics,values):
            cell.setText(text)
        age = decision.get("age_ns")
        if full or "age_ns" not in decision:
            self.freshness.setText("")
        elif age is None:
            self.freshness.setText("No readings")
        else:
            stale = "  ·  Stale" if decision.get("stale") else ""
            self.freshness.setText(f"Reading age  {age/1e6:.1f} ms{stale}")
        risk = decision.get("risk")
        self.risk.setText({None:"Planned","high":"High risk","medium":"Caution","low":"Low risk"}.get(risk,"Unknown"))
        self.risk.setStyleSheet("color:"+("#b83825" if risk=="high" else "#007961"))
        # Never expose measurements from later replay frames in the perceived panel.
        self.history.values = [] if full else (
            self.frames.history(key,decision["pair"],index) if self.journal else self.series[:index+1])
        self.history.maximum = max([1]+[v for v in self.history.values if v is not None])
        self.scale.setText("" if full else f"0 – {self.history.maximum:.1f} m")
        self.history.index = None if full else len(self.history.values)-1
        self.history.update()
        done = 0
        for i,e in enumerate(self.events):
            stage = bisect_right((e["requested_s"],e["start_s"],e["picked_s"],e["dropped_s"]),t)
            done += stage==4
            self.orders.item(i,7).setText(("Scheduled","Waiting","Approaching","In transit","Delivered")[stage])
        self.status.setText(f"{done} / {len(self.events)} delivered")

    def closeEvent(self, event):
        self.timer.stop()
        if self.journal:
            self.frames.close()
        super().closeEvent(event)

    def edit(self):
        self.pause()
        dialog = QDialog(self)
        dialog.setWindowTitle("Next run settings")
        dialog.resize(680,560)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("Pass the saved JSON to --warehouse on the next run.","muted"))
        text = QPlainTextEdit(json.dumps(self.data["config"],indent=2,ensure_ascii=False))
        options = self.data["options"]

        def change(role, value):
            try:
                cfg = json.loads(text.toPlainText())
                cfg["modules"][role] = value
                text.setPlainText(json.dumps(cfg,indent=2,ensure_ascii=False))
            except (ValueError,KeyError,TypeError):
                QMessageBox.warning(dialog,"Settings","Check the modules field in the JSON file.")

        controls = []
        for role,ids in options.items():
            choice = QComboBox()
            choice.addItems(ids)
            choice.setCurrentText(self.data["config"]["modules"][role])
            choice.currentTextChanged.connect(lambda value,k=role:change(k,value))
            controls.extend([label(role),choice])
        row(layout,*controls)
        layout.addWidget(text)

        def save():
            try:
                cfg = json.loads(text.toPlainText())
                if cfg["format"]!=self.data["config"]["format"] or any(
                        cfg["modules"][k] not in ids for k,ids in options.items()):
                    raise ValueError("Check the module assignments.")
                path,_ = QFileDialog.getSaveFileName(dialog,"Save scenario","a03-edited.json","JSON (*.json)")
                if path:
                    with Path(path).open("x",encoding="utf8") as stream:
                        json.dump(cfg,stream,ensure_ascii=False,indent=2,allow_nan=False)
                    dialog.accept()
            except (ValueError,OSError,KeyError,TypeError) as error:
                QMessageBox.warning(dialog,"Save failed",str(error))

        button = QPushButton("Save JSON")
        button.clicked.connect(save)
        row(layout,None,button)
        dialog.exec()


def show(data, path=None):
    from viewer.library import show as show_window
    show_window(lambda: Viewer(data), path)
