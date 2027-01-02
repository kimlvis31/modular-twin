"""Study queue, comparisons and incident navigation for the existing desktop."""
from contextlib import closing
import json
from pathlib import Path
import sys

from PySide6.QtCore import QProcess,Qt
from PySide6.QtWidgets import (QAbstractItemView,QDialog,QDoubleSpinBox,
    QFileDialog,QHBoxLayout,QHeaderView,QLabel,QMessageBox,QPlainTextEdit,QPushButton,
    QSpinBox,QSplitter,QTableWidget,QTableWidgetItem,QVBoxLayout)

from evaluation.report import event,paired,runs
from evaluation.study import PROJECT,read_db


def table(headers):
    grid = QTableWidget(0,len(headers))
    grid.setHorizontalHeaderLabels(headers)
    grid.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    grid.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    grid.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    grid.horizontalHeader().setStretchLastSection(True)
    grid.verticalHeader().hide()
    grid.setAlternatingRowColors(True)
    return grid


def fill(grid,rows):
    grid.setRowCount(0)
    for i,row in enumerate(rows):
        grid.insertRow(i)
        for k,value in enumerate(row):
            text = "—" if value is None else f"{value:.4g}" if isinstance(value,float) else str(value)
            grid.setItem(i,k,QTableWidgetItem(text))


class Studies(QDialog):
    def __init__(self,parent,root,location=None,readonly=False):
        super().__init__(parent)
        self.root,self.location = Path(root),location
        self.study = self.plan = self.selected = None
        self.rows,self.entries = [],[]
        self.setWindowTitle("Experiments" if not readonly else "Recorded events")
        self.resize(1080,735)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.actions = []
        def button(name,callback,box=bar):
            item = QPushButton(name)
            item.setAutoDefault(False)
            item.clicked.connect(callback)
            box.addWidget(item)
            self.actions.append(item)
            return item
        button("Open study",lambda:self.choose(False))
        if not readonly:
            button("New study",lambda:self.choose(True))
            button("Preview plan",self.preview)
            button("Run / Resume",self.run)
            button("Export",self.export)
        bar.addStretch()
        self.status = QLabel("Select a study")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        bar.addWidget(self.status)
        self.stop = QPushButton("Cancel")
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self.cancel)
        bar.addWidget(self.stop)
        if not readonly:
            inputs = QHBoxLayout()
            layout.addLayout(inputs)
            self.controls = []
            for caption,value in (("Entry · m",3.),("Exit · m",3.5),("Minimum · ms",0),("Lead · ms",1000)):
                inputs.addWidget(QLabel(caption))
                box = QDoubleSpinBox() if isinstance(value,float) else QSpinBox()
                box.setRange(0,100 if isinstance(value,float) else 86400000)
                box.setValue(value)
                inputs.addWidget(box)
                self.controls.append(box)
            button("Evaluate recording",self.evaluate,inputs)
        split = QSplitter(Qt.Orientation.Vertical)
        layout.addWidget(split,1)
        self.grid = table(["Run","Site","Policy","Input","Events","Eligible","Detected","Missed",
                           "Unknown","CRC pass","PDR","Availability","Energy · mJ","Compute · s","Analysis · s"])
        self.events = table(["Event","Pair","Start · s","End · s","Min · m","Contact","Lead · ms","Outcome"])
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        for pane in self.grid,self.events,self.log:
            split.addWidget(pane)
        split.setSizes([210,200,175])
        self.grid.currentCellChanged.connect(self.incidents)
        self.events.currentCellChanged.connect(self.details)
        self.events.doubleClicked.connect(self.open_event)
        bottom = QHBoxLayout()
        layout.addLayout(bottom)
        self.baseline = None
        button("Set reference",self.reference,bottom)
        button("Compare with reference",self.compare,bottom)
        bottom.addStretch()
        button("Replay event",self.open_event,bottom)
        self.child = QProcess(self)
        self.child.setWorkingDirectory(str(PROJECT))
        self.child.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.child.readyReadStandardOutput.connect(self.output)
        self.child.finished.connect(self.finish)
        self.child.errorOccurred.connect(self.failed)

    def failed(self,error):
        if error==QProcess.ProcessError.FailedToStart:
            self.log.appendPlainText(self.child.errorString())
            self.finish(1)

    def output(self):
        self.log.appendPlainText(bytes(self.child.readAllStandardOutput()).decode("utf8","replace").rstrip())

    def active(self):
        return self.child.state()!=QProcess.ProcessState.NotRunning

    def start(self,*args):
        if self.active():
            return
        self.log.clear()
        self.status.setText("Working…")
        for action in self.actions:
            action.setEnabled(False)
        self.stop.setEnabled(True)
        self.operation = args[0]
        self.child.start(sys.executable,["-B","-E","-s","-X","utf8","-u",str(PROJECT/"src/main.py"),
                                         "--study","--parent",*map(str,args)])

    def finish(self,code):
        if self.operation=="plan" and code!=0:
            self.plan = None
        for action in self.actions:
            action.setEnabled(True)
        self.stop.setEnabled(False)
        self.reload()
        self.status.setText(("Finished" if code==0 else "Stopped · see log")+"  /  "+self.study.name)

    def cancel(self):
        if QMessageBox.question(self,"Cancel experiment?","Cancel the active job and keep committed windows?",
                                defaultButton=QMessageBox.StandardButton.No)==QMessageBox.StandardButton.Yes:
            self.child.closeWriteChannel()
            self.status.setText("Stopping…")

    def closeEvent(self,event):
        if self.active():
            event.ignore()
            self.cancel()
        else:
            super().closeEvent(event)

    def reject(self):
        if self.active():
            self.cancel()
        else:
            super().reject()

    def choose(self,new):
        method = QFileDialog.getSaveFileName if new else QFileDialog.getOpenFileName
        path,_ = method(self,"Experiment database",str(self.root),"Study (*.study)")
        if path:
            selected = Path(path)
            if new and selected.exists():
                self.log.appendPlainText("Choose an unused study name.")
                return
            self.study = selected
            self.plan = self.baseline = None
            self.log.clear()
            self.reload()

    def ready(self):
        if not self.study:
            self.log.appendPlainText("Open or create a study first.")
        return bool(self.study)

    def preview(self):
        if self.ready():
            plan,_ = QFileDialog.getOpenFileName(self,"Study plan",str(self.root),"JSON (*.json)")
            if plan:
                self.plan = plan
                self.start("plan",plan,self.study,*self.target())

    def target(self):
        return ["--worker-target",self.location.host] if self.location and self.location.remote else []

    def run(self):
        if self.ready() and self.plan:
            self.start("run",self.plan,self.study,*self.target())
        else:
            self.log.appendPlainText("Preview a plan to select it.")

    def export(self):
        if self.ready():
            path,_ = QFileDialog.getSaveFileName(self,"New export folder",str(self.study.with_suffix(".report")))
            if path:
                self.start("export",self.study,path)

    def evaluate(self):
        if self.ready():
            path,_ = QFileDialog.getOpenFileName(self,"Complete recording",str(self.root),"SQLite (*.sqlite *.db)")
            if path:
                opts = [v for name,box in zip(("enter-m","exit-m","minimum-ms","lead-ms"),self.controls)
                        for v in ("--"+name,box.value())]
                self.start("evaluate",path,self.study,*opts)

    def reload(self):
        self.rows = []
        self.grid.setRowCount(0)
        self.events.setRowCount(0)
        self.status.setText(self.study.name)
        if not self.study.exists():
            return
        try:
            with closing(read_db(self.study)) as db:
                self.rows = list(runs(db))
                jobs = db.execute("SELECT id,state,attempts,error FROM jobs").fetchall()
            fill(self.grid,([r["id"][:10],r["site"],r["condition"],r["source_kind"],r["episodes"],
                             r["eligible"],r["detected"],r["missed"],r["unknown_episodes"],r["crc_passed"],
                             r["pdr"],r["availability"],r["energy_mj"],r["execution_s"],r["evaluation_s"]]
                            for r in self.rows))
            for key,state,n,error in jobs:
                self.log.appendPlainText(f"{key[:10]}   {state}   attempts {n}   {error or ''}")
        except Exception as e:
            self.log.appendPlainText(str(e))

    def current(self):
        i = self.grid.currentRow()
        return self.rows[i] if 0<=i<len(self.rows) else None

    def reference(self):
        self.baseline = self.current()
        if self.baseline:
            self.log.setPlainText("Reference  /  "+self.baseline["id"])

    def compare(self):
        try:
            if self.baseline and self.current():
                self.log.setPlainText(json.dumps(paired(self.baseline,self.current()),indent=2))
            else:
                self.log.setPlainText("Select a reference and a candidate.")
        except ValueError as e:
            self.log.setPlainText(str(e))

    def incidents(self):
        r = self.current()
        self.entries = []
        self.events.setRowCount(0)
        if r and not self.active():
            with closing(read_db(self.study)) as db:
                self.entries = [(n,json.loads(detail)) for n,detail in db.execute(
                    "SELECT number,detail FROM episodes WHERE id=? ORDER BY number",(r["id"],))]
            fill(self.events,([n,e["pair"],e["start_ns"]/1e9,e["end_ns"]/1e9,e["minimum_m"],
                               "Yes" if e["contact_ns"] is not None else "No",
                               e["lead_ns"]/1e6 if e["lead_ns"] is not None else None,e["outcome"]]
                              for n,e in self.entries))
            self.log.setPlainText(json.dumps(r,indent=2))

    def evidence(self):
        i = self.events.currentRow()
        if not self.active() and self.current() and 0<=i<len(self.entries):
            try:
                return event_from_study(self.study,self.current()["id"],self.entries[i][0])
            except Exception as exc:
                self.log.setPlainText(str(exc))

    def details(self):
        info = self.evidence()
        if info:
            self.log.setPlainText(json.dumps(info,indent=2))

    def open_event(self):
        if not self.active():
            self.selected = self.evidence()
            if self.selected:
                self.accept()


def event_from_study(path,key,number):
    with closing(read_db(path)) as db:
        return event(db,key,number)
