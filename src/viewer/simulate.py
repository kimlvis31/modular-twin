"""Native warehouse experiment builder using the controller's registered modules."""
from datetime import datetime
import json
from pathlib import Path
import sys
from uuid import uuid4

from PySide6.QtCore import QProcess, Qt, Signal
from PySide6.QtWidgets import (QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel,
                               QProgressBar, QPushButton, QVBoxLayout, QWidget)

from controller.experiment import DEFAULT, settings
from core.registry import discover
from network.pipeline import resolve
from viewer.studio import options

ROOT = Path(__file__).resolve().parents[2]
STYLE = """
QWidget {color:#193d49; font:14px "Segoe UI";}
QFrame#panel {background:white; border:1px solid #d1dfe3; border-radius:10px;}
QLabel#section {color:#0b7667; font:bold 13px "Segoe UI";}
QLabel#title {font:bold 21px "Segoe UI";}
QLabel#muted {color:#536f7a;}
QComboBox, QPushButton {background:#f8fbfc; border:1px solid #bed2d8; padding:8px 12px; border-radius:5px;}
QPushButton:hover, QComboBox:hover {border-color:#128976;}
QPushButton#run {background:#087965; color:white; border-color:#087965; font-weight:bold; padding:10px 24px;}
QPushButton:disabled, QPushButton#run:disabled {background:#e6eeef;color:#78949d;border-color:#cedeeb;}
QProgressBar {background:#d9e6e8; border:0;}
QProgressBar::chunk {background:#0e8772;}
"""


def label(text, style='muted'):
    item = QLabel(text)
    item.setObjectName(style)
    item.setTextFormat(Qt.TextFormat.PlainText)
    return item


def panel():
    widget = QFrame()
    widget.setObjectName('panel')
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(24,22,24,22)
    layout.setSpacing(14)
    return widget, layout


class Simulation(QWidget):
    open_requested = Signal(object)

    def __init__(self, root):
        super().__init__()
        self.setStyleSheet(STYLE)
        self.root = root
        self.path = self.config = None
        self.choices = {}
        self.cancelling = False
        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(ROOT))
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_error)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28,20,28,22)
        layout.setSpacing(16)
        header = QHBoxLayout()
        header.addWidget(label('Warehouse simulation','title'))
        header.addStretch()
        self.reload = QPushButton('Reload modules')
        self.reload.clicked.connect(self.populate)
        header.addWidget(self.reload)
        layout.addLayout(header)
        cards = QHBoxLayout()
        cards.setSpacing(18)
        layout.addLayout(cards,1)
        self.parameters, left = panel()
        cards.addWidget(self.parameters,4)
        left.addWidget(label('EXPERIMENT','section'))
        fields = QFormLayout()
        fields.setVerticalSpacing(16)
        fields.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.scenario = QComboBox()
        for path in sorted(DEFAULT.parent.glob('*.json')):
            self.scenario.addItem(path.stem, str(path))
        self.scenario.setCurrentText(DEFAULT.stem)
        fields.addRow('Scenario', self.scenario)
        self.sensing = QComboBox()
        for value, key in [('Fixed and adaptive','both'),('Fixed','fixed'),('Adaptive','adaptive')]:
            self.sensing.addItem(value,key)
        fields.addRow('Sensing',self.sensing)
        self.radio = QComboBox()
        fields.addRow('Radio',self.radio)
        left.addLayout(fields)
        self.details = label('')
        self.details.setWordWrap(True)
        left.addWidget(self.details)
        left.addStretch()
        left.addWidget(label('Physics    /    Local linear model'))
        self.modules, right = panel()
        cards.addWidget(self.modules,5)
        right.addWidget(label('SYSTEM MODULES','section'))
        self.roles = QFormLayout()
        self.roles.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.roles.setVerticalSpacing(16)
        right.addLayout(self.roles)
        right.addStretch()
        hint = label('Each role lists modules with matching input and output ports.')
        hint.setWordWrap(True)
        right.addWidget(hint)
        self.status = label('Ready')
        self.status.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0,0)
        self.bar.setFixedHeight(4)
        self.bar.hide()
        layout.addWidget(self.bar)
        bottom = QHBoxLayout()
        bottom.addWidget(self.status,1)
        self.open_result = QPushButton('Open in Replay')
        self.open_result.clicked.connect(lambda: self.open_requested.emit(self.path))
        self.open_result.setEnabled(False)
        bottom.addWidget(self.open_result)
        self.run = QPushButton('Run simulation')
        self.run.setObjectName('run')
        self.run.clicked.connect(self.execute)
        bottom.addWidget(self.run)
        layout.addLayout(bottom)
        self.scenario.currentIndexChanged.connect(self.populate)
        self.populate()

    def populate(self):
        self.config = None
        self.choices.clear()
        self.radio.clear()
        self.run.setEnabled(False)
        self.open_result.setEnabled(False)
        self.details.clear()
        while self.roles.rowCount():
            self.roles.removeRow(0)
        try:
            config = settings(self.scenario.currentData())
            registry = discover()
            for role, ids in options(config['modules']).items():
                choice = QComboBox()
                for key in ids:
                    item = registry[key].metadata
                    choice.addItem(f"{key.upper()}   /   {item['name']}    ·    {item['version']}",key)
                choice.setCurrentIndex(choice.findData(config['modules'][role]))
                self.roles.addRow(role.replace('_',' ').capitalize(),choice)
                self.choices[role] = choice
            if 'radio_profile' not in config:
                self.radio.addItem('Geometry','geometry')
            self.radio.addItem('MATLAB UWB','matlab')
            self.sensing.setCurrentIndex(0 if len(config['policies'])>1 else
                                         self.sensing.findData(config['policies'][0]))
            self.details.setText(f"{config['fleet']} forklift(s)   ·   {config['people']} worker(s)\n"
                                 f"{config['seconds']} s at {config['rate_hz']} Hz   ·   Start {config['start_s']} s")
            self.config = config
            self.status.setText('Ready   /   Saves a new local .mtr recording')
            self.run.setEnabled(True)
        except (ValueError, KeyError, TypeError, OSError, ImportError) as exc:
            self.status.setText(str(exc))

    def running(self):
        return self.process.state()!=QProcess.ProcessState.NotRunning

    def cancel(self):
        if self.running() and not self.cancelling:
            self.cancelling = True
            self.status.setText('Cancelling simulation…')
            self.process.closeWriteChannel()

    def busy(self, active):
        for widget in (self.run,self.reload,self.parameters,self.modules):
            widget.setEnabled(not active)
        self.bar.setVisible(active)

    def execute(self):
        if self.running() or not self.config:
            return
        selected = {role:box.currentData() for role,box in self.choices.items()}
        try:
            resolve(selected,self.config.get('graph'))
            self.root.mkdir(exist_ok=True,parents=True)
        except (ValueError,KeyError,TypeError,OSError) as exc:
            self.status.setText(str(exc))
            return
        name = self.scenario.currentText()
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        self.path = self.root / f'{name}-{stamp}-{uuid4().hex[:6]}.mtr'
        args = ['-B','-E','-s',str(ROOT/'src/main.py'),'--warehouse',self.scenario.currentData(),
                '--record',str(self.path),'--sensing',self.sensing.currentData()]
        for role, key in selected.items():
            args.extend(['--assign',f'{role}={key}'])
        if self.radio.currentData()=='matlab':
            args.extend(['--radio','matlab','--channel','auto'])
        args.append('--viewer-run')
        self.cancelling = False
        self.busy(True)
        self.open_result.setEnabled(False)
        self.status.setText('Running   /   ' + self.path.name)
        self.process.start(sys.executable,args)

    def process_error(self,error):
        if error == QProcess.ProcessError.FailedToStart:
            self.busy(False)
            self.status.setText(self.process.errorString())

    def finished(self,code,exit_status):
        self.busy(False)
        errors = bytes(self.process.readAllStandardError()).decode(errors='replace').strip()
        output = bytes(self.process.readAllStandardOutput()).decode(errors='replace')
        if self.cancelling and not self.path.is_file():
            self.status.setText('Simulation cancelled')
            return
        if code or exit_status != QProcess.ExitStatus.NormalExit or not self.path.is_file():
            self.status.setText((errors or output or 'Simulation failed')[-350:])
            return
        self.open_result.setEnabled(True)
        try:
            summary = json.loads(output[output.index('{'):])
            count = len(summary['runs'])
            result = f"{summary['steps']} steps   ·   {count} " + ('condition' if count==1 else 'conditions')
        except (KeyError,ValueError,TypeError):
            result = 'Recording saved'
        self.status.setText(f'Complete   /   {result}\n{self.path.name}')
