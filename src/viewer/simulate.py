"""Native warehouse experiment builder using the controller's registered modules."""
from contextlib import closing
from datetime import datetime
import sqlite3
import zlib
import json
from pathlib import Path
import sys
from uuid import uuid4

from PySide6.QtCore import QProcess, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QLineEdit, QSpinBox, QFormLayout, QFrame, QHBoxLayout, QLabel,
                               QProgressBar, QPushButton, QScrollArea, QVBoxLayout, QWidget)

from controller.experiment import DEFAULT, settings
from radio.rt_options import DEFAULTS, DIFFRACTION_OPTIONS, NUMBERS, SWITCHES, flag
from core.registry import discover
from network.pipeline import resolve
from viewer.studio import options
from radio.device import BANDWIDTH, DEFAULT_SUBBANDS, FREQUENCY_MODELS, MAX_SUBBANDS

ROOT = Path(__file__).resolve().parents[2]
STYLE = """
QWidget {color:#193d49; font:14px "Segoe UI";}
QFrame#panel {background:white; border:1px solid #d1dfe3; border-radius:10px;}
QLabel#section {color:#0b7667; font:bold 13px "Segoe UI";}
QLabel#title {font:bold 21px "Segoe UI";}
QLabel#muted {color:#536f7a;}
QCheckBox:disabled {color:#829399;}
QComboBox, QSpinBox, QPushButton {background:#f8fbfc; border:1px solid #bed2d8; padding:8px 12px; border-radius:5px;}
QComboBox, QSpinBox {padding:5px 12px;}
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


def resume_arguments(path):
    """Reconstruct the standard viewer profile. Never run a command or host from SQLite."""
    from common.protocol import check, digest
    from storage.journal import read_db, read_header
    from environments.warehouse.base import SITES
    with closing(read_db(path)) as db:
        header,summary = read_header(db)
    m = header["manifest"]
    cfg = m["config"]
    check(summary is None,"Run already completed")
    check(m.get("execution",{}).get("mode")=="interactive" and m["physics"]=="isaac"
          and cfg["interactive"].get("checkpoint")==1,"Select a resumable Interactive recording")
    check(header["manifest_id"]=="m"+digest(m) and m["scene_hash"]==digest(header["scene"]),
          "Interactive manifest mismatch")
    args = ["--interactive","--resume","--physics","isaac","--journal",str(path.resolve()),
            "--warehouse",str(DEFAULT.with_name("a03_people.json"))]
    check("firmware" in cfg,"Older runs can be replayed, not resumed with different firmware")
    args.extend(["--firmware",cfg["firmware"]["host"],"--anchor-firmware",cfg["firmware"]["anchor"],
                 "--tag-firmware",cfg["firmware"]["tag"],"--baud",str(cfg["serial_port"]["baud"])])
    if cfg.get("fidelity"):
        f = cfg["fidelity"]
        check(f["version"]==1 and f["cargo_material"] in ("wood","chipboard","plywood"),"Unknown fidelity profile")
        args.extend(["--fidelity","detailed","--cargo-material",f["cargo_material"],
                     "--brake-ticks",str(int(cfg["interactive"]["ramp_ticks"]))])
        if f["iq_ns"]:
            args.extend(["--iq-events",":".join(str(int(x)) for x in f["iq_ns"])])
    rt = cfg["rt_events"]
    plan = rt["frequency_plan"]
    for option,value,choices in (
            ("schedule",cfg["schedule_id"],SITES),
            ("sensing",cfg["policies"][0],("fixed","adaptive")),
            ("actuation",cfg["interactive"]["policy"],("risk","observe")),
            ("receiver",m["receiver"],("early","adaptive","peak")),
            ("frequency-model",plan["model"],FREQUENCY_MODELS),
            ("dwm-channel",cfg["device"]["channel"],(5,9))):
        check(value in choices,"Invalid Interactive profile")
        args.extend(["--"+option,str(value)])
    args.extend(["--start-s",str(int(cfg["start_s"])),"--seconds",str(int(cfg["seconds"]))])
    if plan["model"]=="subband":
        args.extend(["--subbands",str(len(plan["frequencies_hz"]))])
    if "system" in cfg:
        options = {k:v for k,v in cfg["system"].items() if k not in ("devices","version")}
        args.extend(["--system",json.dumps(options,separators=(",",":"))])
    else:
        resolve(cfg["modules"],cfg.get("graph"))
    for role,key in ({} if "system" in cfg else cfg["modules"]).items():
        args.append(f"--assign={role}={key}")
    for key,default in DEFAULTS.items():
        if rt[key]!=default:
            if key in SWITCHES:
                args.append(flag(key,enabled=rt[key]))
            else:
                args.extend([flag(key),str(int(rt[key]))])
    if m["execution"].get("concurrent_radio"):
        args.extend(["--concurrent-radio","--rt-workers",str(m["execution"]["rt_workers"]),
                     "--matlab-engines",str(m["runtime"]["engines"]),
                     "--matlab-batch-size",str(m["execution"]["matlab_batch_size"])])
    if m["execution"]["serial"]:
        args.append("--serial")
    if m["runtime"].get("gpu_batch"):
        args.append("--uwb-gpu-batch")
    elif m["runtime"].get("gpu_fft"):
        args.append("--uwb-gpu")
    return args


class Simulation(QWidget):
    open_requested = Signal(object)
    event_requested = Signal(object)

    def __init__(self, root):
        super().__init__()
        self.setStyleSheet(STYLE)
        self.root = root
        self.path = self.config = None
        self.choices = {}
        self.durations = {}
        self.cancelling = False
        self.remaining = ''
        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(ROOT))
        self.process.finished.connect(self.finished)
        self.process.readyReadStandardOutput.connect(self.progress)
        self.output = bytearray()
        self.fragment = b''
        self.process.errorOccurred.connect(self.process_error)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28,20,28,22)
        layout.setSpacing(16)
        header = QHBoxLayout()
        header.addWidget(label('Warehouse simulation','title'))
        header.addStretch()
        self.studies = QPushButton("Experiments")
        self.studies.clicked.connect(self.experiments)
        header.addWidget(self.studies)
        self.open_input = QPushButton("Open Batch SQLite")
        self.open_input.clicked.connect(self.choose_input)
        header.addWidget(self.open_input)
        self.resume_run = QPushButton("Resume Interactive")
        self.resume_run.setToolTip("Continue a partial Interactive SQLite run on the selected Isaac Sim host")
        self.resume_run.clicked.connect(self.resume_interactive)
        header.addWidget(self.resume_run)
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
        fields.setVerticalSpacing(7)
        fields.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.scenario = QComboBox()
        from environments.warehouse.base import SITES
        for key in SITES:
            if (ROOT/'outputs'/key/'schedule.json').is_file():
                self.scenario.addItem(key, str(DEFAULT.with_name('a03_people.json')))
        for path in sorted(DEFAULT.parent.glob('*.json')):
            self.scenario.addItem("A03 People" if path.stem=="a03_people" else path.stem, str(path))
        self.scenario.setCurrentIndex(self.scenario.findData(str(DEFAULT)))
        self.fields = fields
        fields.addRow('Scenario', self.scenario)
        self.target = lambda:None
        self.mode = QComboBox()
        self.mode.addItem("Batch","batch")
        self.mode.addItem("Interactive","interactive")
        fields.addRow("Mode",self.mode)
        self.actuation = QComboBox()
        self.actuation.addItem("Brake on high risk","risk")
        self.actuation.addItem("Observe only","observe")
        self.actuation.setToolTip("Kinematic route following. A valid high-risk signal slows the vehicle from the next control boundary.")
        fields.addRow("Vehicle control",self.actuation)
        self.fidelity = QComboBox()
        self.fidelity.addItem("Baseline","baseline")
        self.fidelity.addItem("Detailed · clearance and radio diagnostics","detailed")
        self.fidelity.setToolTip("USD part distances and endpoint Doppler. Uncalibrated board and material assumptions.")
        fields.addRow("Physical model",self.fidelity)
        self.cargo_material = QComboBox()
        self.cargo_material.addItems(["wood","chipboard","plywood"])
        self.cargo_material.setToolTip("Assumed ITU material for the payload. Separate pallet pieces retain wood.")
        fields.addRow("Payload material",self.cargo_material)
        self.brake_ticks = QSpinBox()
        self.brake_ticks.setRange(1,600)
        self.brake_ticks.setValue(30)
        self.brake_ticks.setSuffix(" ticks at 60 Hz")
        fields.addRow("Brake ramp",self.brake_ticks)
        self.iq_events = QLineEdit()
        self.iq_events.setPlaceholderText("Off · enter start:end in ns")
        self.iq_events.setToolTip("Run-relative TX times, end excluded. Up to 100 ms. Over 10 MiB per evaluated link.")
        fields.addRow("I/Q capture",self.iq_events)
        self.sensing = QComboBox()
        for value, key in [('Fixed and adaptive','both'),('Fixed','fixed'),('Adaptive','adaptive')]:
            self.sensing.addItem(value,key)
        fields.addRow('Sensing',self.sensing)
        from hardware.firmware import discover, default_name
        self.condition = QComboBox()
        fields.addRow("Recorded traffic",self.condition)
        self.programs = {}
        for role,title in (("host","Firmware"),("anchor","Anchor"),("tag","Tag")):
            box = self.programs[role] = QComboBox()
            if role!="host":
                box.addItem("Use deployment",None)
            for key,spec in discover().items():
                if role=="host" or role in spec.metadata["roles"]:
                    box.addItem(spec.metadata["name"],key)
            if role=="host":
                box.setCurrentIndex(max(0,box.findData(default_name(discover()))))
            fields.addRow(title,box)
        self.baud = QSpinBox()
        self.baud.setRange(1,10000000)
        self.baud.setValue(1000000)
        fields.addRow("Serial baud",self.baud)
        self.parallel = QComboBox()
        self.parallel.addItem("Automatic","auto")
        self.parallel.addItem("Sequential","serial")
        self.parallel.addItem("Parallel","parallel")
        self.parallel.addItem("Window parallel","window")
        self.parallel.setToolTip("Parallel requires a supported full schedule for Fixed. Window parallel limits execution to a single control interval.")
        fields.addRow("Execution",self.parallel)
        self.scope = label("","muted")
        self.scope.setWordWrap(True)
        fields.addRow("Parallelism",self.scope)
        self.radio = QComboBox()
        self.frequency_model = QComboBox()
        for key, name in FREQUENCY_MODELS.items():
            self.frequency_model.addItem(name,key)
        self.frequency_model.setToolTip("Center and nominal carrier coincide on DWM3001CDK channels 5 and 9.")
        self.subbands = QSpinBox()
        self.subbands.setRange(1,MAX_SUBBANDS)
        self.subbands.setValue(DEFAULT_SUBBANDS)
        self.subbands.setToolTip("Each interval requires a separate trace at the same transmission time.")
        self.concurrent_radio = QCheckBox("Parallel radio within each physics window")
        self.concurrent_radio.setToolTip("Preserve the control barrier. Only independent device reservations can overlap.")
        self.concurrent_radio.toggled.connect(self.execution_options)
        fields.addRow(self.concurrent_radio)
        self.rt_workers = QSpinBox()
        self.rt_workers.setRange(1,8)
        self.rt_workers.setValue(2)
        self.rt_workers.setToolTip("Independent CUDA scenes for confirmed radio transmissions.")
        fields.addRow("RT workers",self.rt_workers)
        self.pipeline = QCheckBox("Overlap RT and MATLAB")
        self.pipeline.setToolTip("Process completed radio work immediately and overlap one ordered SQLite write.")
        fields.addRow(self.pipeline)
        self.engines = QSpinBox()
        self.engines.setRange(1,8)
        self.engines.setValue(4)
        self.engines.setToolTip('Up to eight independent CPU sessions. Use fewer to reduce memory use.')
        fields.addRow('MATLAB engines',self.engines)
        self.receive_size = QComboBox()
        self.receive_size.addItem("Automatic",None)
        for size in (1,2,4,8):
            self.receive_size.addItem(str(size),size)
        self.receive_size.setToolTip("Ready receive operations per call. Automatic uses 2 for fixed Batch and 1 for Adaptive or Interactive.")
        fields.addRow("MATLAB batch size",self.receive_size)
        self.gpu_fft = QCheckBox('GPU receiver FFT')
        self.gpu_fft.setToolTip('Experimental. Requires local MATLAB Parallel Computing Toolbox. Speed depends on hardware.')
        fields.addRow('Acceleration',self.gpu_fft)
        self.storage = QComboBox()
        self.storage.addItems(["COL", "CTD"])
        fields.addRow("Storage",self.storage)
        self.start_s = QSpinBox()
        self.seconds = QSpinBox()
        for box, caption, minimum in ((self.start_s,"Start",0),(self.seconds,"Duration",1)):
            box.setRange(minimum,86400)
            box.setSuffix(" s")
            fields.addRow(caption,box)
        self.storage.currentTextChanged.connect(self.interval)
        self.start_s.valueChanged.connect(self.interval)
        left.addLayout(fields)
        self.details = label('')
        self.details.setWordWrap(True)
        left.addWidget(self.details)
        left.addStretch()
        self.physics = label('')
        left.addWidget(self.physics)
        self.modules, right = panel()
        module_scroll = QScrollArea()
        module_scroll.setFrameShape(QFrame.Shape.NoFrame)
        module_scroll.setWidgetResizable(True)
        module_scroll.setWidget(self.modules)
        cards.addWidget(module_scroll,5)
        right.addWidget(label('SYSTEM MODULES','section'))
        self.roles = QFormLayout()
        self.roles.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.roles.setVerticalSpacing(9)
        right.addLayout(self.roles)
        from viewer.system_form import SystemForm
        self.system = SystemForm()
        right.addWidget(self.system)
        self.system.period.valueChanged.connect(self.execution_options)
        self.system.port.currentIndexChanged.connect(self.execution_options)
        self.system.overrides.textChanged.connect(self.execution_options)
        self.system.extra.textChanged.connect(self.execution_options)
        self.system.apps["controller"].currentIndexChanged.connect(self.execution_options)
        right.addWidget(label("RADIO","section"))
        self.radio_fields = QFormLayout()
        self.radio_fields.setVerticalSpacing(8)
        self.radio_fields.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.radio_fields.addRow("MATLAB UWB",self.radio)
        self.radio_fields.addRow("Frequency model",self.frequency_model)
        self.radio_fields.addRow("Sub-bands",self.subbands)
        right.addLayout(self.radio_fields)
        self.effects_box = QWidget()
        right.addWidget(self.effects_box)
        options_layout = QVBoxLayout(self.effects_box)
        options_layout.setContentsMargins(0,0,0,0)
        options_layout.addWidget(label("SIONNA RT","section"))
        columns = QHBoxLayout()
        columns.setSpacing(20)
        options_layout.addLayout(columns)
        propagation = QVBoxLayout()
        propagation.setSpacing(7)
        columns.addLayout(propagation)
        propagation.addWidget(label("Propagation"))
        self.rt_effects = {}
        for key,(text,default) in SWITCHES.items():
            box = QCheckBox(text)
            self.rt_effects[key] = box
            box.setChecked(default)
            if key in DIFFRACTION_OPTIONS:
                child = QHBoxLayout()
                child.setContentsMargins(19,0,0,0)
                child.addWidget(box)
                propagation.addLayout(child)
                box.setEnabled(self.rt_effects["diffraction"].isChecked())
                self.rt_effects["diffraction"].toggled.connect(box.setEnabled)
            elif key!="deterministic":
                propagation.addWidget(box)
        propagation.addStretch()
        computation = QFormLayout()
        computation.setVerticalSpacing(6)
        computation.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        columns.addLayout(computation,1)
        self.rt_numbers = {}
        for key,(text,default,minimum) in NUMBERS.items():
            if key=="depth":
                computation.addRow(label("Computation"))
            elif key=="seed":
                computation.addRow(label("Reproducibility"))
            value = QSpinBox()
            value.setRange(minimum,2147483647)
            value.setValue(default)
            self.rt_numbers[key] = value
            computation.addRow(text,value)
        computation.addRow(self.rt_effects["deterministic"])
        self.rt_numbers["depth"].setToolTip("Maximum interactions per path. Zero traces only direct paths.")
        self.rt_numbers["rays"].setToolTip("Samples per transmitting source. Higher values increase GPU work.")
        self.rt_numbers["max_paths"].setToolTip("Independent path limit per source. Larger buffers use more GPU memory.")
        self.rt_numbers["seed"].setToolTip("Seed for Sionna RT path generation.")
        self.rt_effects["deterministic"].setToolTip("Use deterministic path generation. This can increase GPU memory use.")
        self.rt_effects["edge_diffraction"].setToolTip("Include diffraction at open edges.")
        self.rt_effects["diffraction_lit_region"].setToolTip("Include diffraction in the illuminated region.")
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
        self.sensing.currentIndexChanged.connect(self.execution_options)
        self.mode.currentIndexChanged.connect(self.change_mode)
        self.fidelity.currentIndexChanged.connect(self.execution_options)
        self.parallel.currentIndexChanged.connect(self.execution_options)
        for box in self.programs.values():
            box.currentIndexChanged.connect(self.execution_options)
        self.frequency_model.currentIndexChanged.connect(self.execution_options)
        self.subbands.valueChanged.connect(self.band_width)
        self.band_width()
        self.scenario.currentIndexChanged.connect(self.populate)
        self.populate()

    def choose_input(self):
        path,_ = QFileDialog.getOpenFileName(self,"Open motion or recorded traffic",str(self.root),
                                              "SQLite (*.sqlite *.db *.sqlite3)")
        if path:
            self.add_input(Path(path))

    def add_input(self,path):
        from storage.journal import read_db,read_header
        from storage.physical import load
        try:
            with closing(read_db(path)) as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='physical'").fetchone():
                    meta,source = load(path)
                    cfg = settings(DEFAULT.with_name("a03_people.json"))
                    from environments.warehouse.people import select_schedule
                    select_schedule(cfg,meta["site"],source)
                    kind,conditions = "physical",[]
                else:
                    head,end = read_header(db)
                    cfg = head["manifest"]["config"]
                    if not end or not cfg.get("rt_events") or head["manifest"].get("radio")=="recorded":
                        raise ValueError("Select a finished physical Batch run")
                    if cfg.get("interactive"):
                        self.scenario.addItem(f"Batch Physical / {path.name}",
                            ("physical",path,dict(cfg,seconds=cfg["start_s"]+cfg["seconds"]),[]))
                        self.scenario.setCurrentIndex(self.scenario.count()-1)
                    kind = "sensors"
                    conditions = [name for name,row in end["runs"].items()
                                  if row.get("delivered") or row.get("serial_frames")]
                    if not conditions and cfg.get("interactive"):
                        return
                    if not conditions:
                        raise ValueError("This run contains no delivered sensor reports")
            self.scenario.addItem(f"Batch {kind.title()} / {path.name}",(kind,path,cfg,conditions))
            self.scenario.setCurrentIndex(self.scenario.count()-1)
        except (ValueError,TypeError,KeyError,IndexError,OSError,sqlite3.Error,EOFError) as exc:
            self.status.setText(str(exc))

    def band_width(self):
        self.subbands.setSuffix(f"  ×  {BANDWIDTH/1e6/self.subbands.value():.6g} MHz")

    def change_mode(self):
        live = self.mode.currentData()=="interactive"
        if live and self.sensing.currentData()=="both":
            self.sensing.setCurrentIndex(self.sensing.findData("fixed"))
        self.execution_options()

    def execution_options(self):
        if not self.config:
            return
        base = bool(self.config.get("schedule_id")) and self.input_kind!="sensors"
        selectable = base and not self.input_kind
        self.fields.setRowVisible(self.mode,selectable)
        live = selectable and self.mode.currentData()=="interactive"
        self.fields.setRowVisible(self.actuation,live)
        self.fields.setRowVisible(self.fidelity,base)
        detailed = base and self.fidelity.currentData()=="detailed"
        self.fields.setRowVisible(self.cargo_material,detailed)
        self.fields.setRowVisible(self.iq_events,detailed)
        self.fields.setRowVisible(self.brake_ticks,detailed and live)
        self.fields.setRowVisible(self.sensing,not base and not self.config.get("system"))
        self.system.setVisible(base)
        self.system.motion(live)
        self.sensing.model().item(0).setEnabled(not live)
        if base:
            site = self.config["schedule_id"]
            self.physics.setText(f"Interactive    /    {site}    ·    Isaac Sim + Sionna RT" if live else
                                 f"Batch Physical    /    {site}    ·    Sionna RT")
        self.radio_fields.setRowVisible(self.frequency_model,base)
        self.effects_box.setVisible(base)
        self.radio_fields.setRowVisible(self.subbands,base and self.frequency_model.currentData()=="subband")
        single = self.sensing.currentData()!="both"
        for box in [*self.programs.values(),self.baud]:
            self.fields.setRowVisible(box,base)
        self.engines.setMaximum(8)
        self.fields.setRowVisible(self.concurrent_radio,live)
        parallel_live = live and self.concurrent_radio.isChecked()
        batch_options = base and single and not live and self.parallel.currentData()!="serial"
        self.fields.setRowVisible(self.rt_workers,batch_options or parallel_live)
        self.fields.setRowVisible(self.receive_size,batch_options or parallel_live)
        self.fields.setRowVisible(self.pipeline,batch_options)
        self.fields.setRowVisible(self.parallel,base and single and not live)
        self.fields.setRowVisible(self.scope,base and single and not live)
        if base and single and not live:
            from controller.horizon import capability
            host = self.programs["host"].currentData()
            selection = {role:box.currentData() or host for role,box in self.programs.items()}
            fixed = self.system.period.value()>0
            available = capability(selection) if fixed and self.system.independent() else None
            mode = self.parallel.currentData()
            scope = {"full":"Full horizon", "sessions":"Full horizon · independent sessions",
                     None:"Within each control window"}[available]
            if mode=="serial":
                scope = "Sequential reference"
            elif mode=="window":
                scope = "Within each control window"
            elif fixed and mode=="parallel" and not available:
                scope = "Within each control window"
            self.scope.setText(scope)
            self.pipeline.setText("Overlap radio, server and storage" if available and mode!="window" else "Overlap RT and MATLAB")
        self.fields.setRowVisible(self.engines,batch_options or parallel_live
                                  or (not base and self.config["jobs"]=="a03_people" and self.input_kind!="sensors"))
        self.fields.setRowVisible(self.gpu_fft,not live and self.input_kind!="sensors" and
                                  self.radio.currentData() in ("5","9") and
                                  (not base or not single or self.parallel.currentData()=="serial"))

    def populate(self):
        self.config = None
        self.mode.setCurrentIndex(0)
        self.choices.clear()
        self.radio.clear()
        self.run.setEnabled(False)
        self.open_result.setEnabled(False)
        self.details.clear()
        while self.roles.rowCount():
            self.roles.removeRow(0)
        try:
            entry = self.scenario.currentData()
            self.input_kind,self.input_path = None,None
            self.condition.clear()
            if isinstance(entry,tuple):
                self.input_kind,self.input_path,config,conditions = entry
                self.condition.addItems(conditions)
            else:
                config = settings(entry)
            sensors = self.input_kind=="sensors"
            self.fields.setRowVisible(self.condition,sensors)
            self.radio.setEnabled(not sensors)
            self.start_s.setEnabled(not sensors)
            self.seconds.setEnabled(not sensors)
            from environments.warehouse.people import select_schedule, SITES
            if self.scenario.currentText() in SITES:
                select_schedule(config,self.scenario.currentText())
            legacy = not config.get("schedule_id") or (sensors and not config.get("system"))
            registry = discover() if legacy else {}
            for role, ids in (options(config["modules"]) if legacy else {}).items():
                choice = QComboBox()
                for key in ids:
                    item = registry[key].metadata
                    choice.addItem(f"{key.upper()}   /   {item['name']}    ·    {item['version']}",key)
                choice.setCurrentIndex(choice.findData(config['modules'][role]))
                self.roles.addRow(role.replace('_',' ').capitalize(),choice)
                self.choices[role] = choice
                choice.currentIndexChanged.connect(self.execution_options)
            people = config['jobs'] == 'a03_people'
            if people or config.get('device') or config.get('schedule_id'):
                for channel in (5,9):
                    self.radio.addItem(f'DWM3001CDK   /   Channel {channel}',str(channel))
                self.radio.setCurrentIndex(self.radio.findData(str(config.get('device',{}).get('channel',5))))
            else:
                self.radio.addItem('HRP   /   Automatic LOS and NLOS','matlab')
            self.config = config
            self.fields.setRowVisible(self.engines,people and not config.get('schedule_id'))
            self.fields.setRowVisible(self.gpu_fft,self.radio.currentData() in ('5','9'))
            self.fields.setRowVisible(self.storage,people)
            self.storage.setCurrentText(config.get('storage','COL'))
            self.start_s.setMinimum(config["start_s"] if self.input_kind and config.get("interactive") else 0)
            self.start_s.setMaximum(86400)
            self.start_s.setValue(config['start_s'])
            if sensors:
                self.seconds.setMaximum(86400)
            else:
                self.interval()
            self.seconds.setValue(config['seconds'])
            base = bool(config.get("schedule_id"))
            self.engines.setMaximum(2 if base else 8)
            self.engines.setValue(2 if base else 4)
            self.parallel.setCurrentIndex(0)
            self.physics.setText('Motion    /    A03 People schedule' if people else 'Physics    /    Local linear model')
            if config.get('schedule_id'):
                self.physics.setText('Batch Physical    /    ' + config['schedule_id'] + '    ·    Sionna RT')
            self.sensing.setCurrentIndex(0 if len(config['policies'])>1 else
                                         self.sensing.findData(config['policies'][0]))
            if base and not sensors:
                self.sensing.setCurrentIndex(self.sensing.findData("fixed"))
            if sensors:
                self.physics.setText("Recorded sensor traffic · Read only")
            self.execution_options()
            self.status.setText('Ready   /   Saves every step to a new SQLite recording')
            self.run.setEnabled(True)
        except (ValueError, KeyError, TypeError, OSError, ImportError) as exc:
            self.status.setText(str(exc))

    def interval(self):
        cfg = self.config
        if not cfg or self.input_kind=='sensors':
            return
        limit = 86400
        people = cfg['jobs'] == 'a03_people'
        if people:
            from environments.warehouse.people import schedule_folder
            schedule = schedule_folder(self.storage.currentText()) / 'schedule.json'
            if schedule.is_file():
                try:
                    key = (schedule,schedule.stat().st_mtime_ns)
                    if key not in self.durations:
                        self.durations[key] = int(json.loads(schedule.read_text(encoding='utf8'))['duration_s'])
                    limit = self.durations[key]
                except (OSError, ValueError, KeyError, TypeError):
                    limit = 86400
            self.start_s.setMaximum(limit-1)
        if cfg.get('schedule_id'):
            limit = cfg['seconds']
            self.start_s.setMaximum(limit-1)
        self.seconds.setMaximum(limit-self.start_s.value() if people or cfg.get('schedule_id') else limit)
        anchors = 4 if people or cfg.get('schedule_id') else 1
        links = cfg['fleet'] * anchors * cfg['people']
        self.details.setText(f"{cfg['fleet']} forklifts   ·   {cfg['people']} workers   ·   {links} links"
                             f"   ·   Control {cfg['rate_hz']} Hz" +
                             (f"   ·   Schedule {limit} s" if people and limit < 86400 else ""))

    def progress(self):
        chunk = bytes(self.process.readAllStandardOutput())
        self.output.extend(chunk)
        *lines, self.fragment = (self.fragment + chunk).split(b'\n')
        for line in lines:
            parts = line.split()
            if self.cancelling:
                continue
            if parts[:1]==[b"REMAINING"]:
                self.remaining = ""
                if len(parts)==4 and parts[1] in (b"radio",b"record"):
                    try:
                        low,high = map(float,parts[2:])
                        self.remaining = f"   /   Stage estimate {low:.0f}-{high:.0f} s"
                    except ValueError:
                        pass
            if len(parts)==2 and parts[0]==b"PHASE":
                self.remaining = ""
                message = {b"initialize":"Initializing devices", b"restore":"Restoring checkpoint",
                           b"ssh":"Starting registered worker", b"connect":"Connecting to worker",
                           b"physics_start":"Preparing physics", b"schedule":"Scheduling transmissions",
                           b"reconnect":"Reconnecting worker", b"audit":"Checking recording",
                           b"finalize":"Finalizing recording", b"shutdown":"Closing engines"}.get(parts[1])
                if message:
                    self.bar.setRange(0,0)
                    self.status.setText(message)
            if len(parts)==3 and parts[0]==b"RADIO" and parts[1].isdigit() and parts[2].isdigit():
                k,n = map(int,parts[1:])
                self.bar.setRange(0,n)
                self.bar.setValue(k)
                self.status.setText(f"Radio   /   {k:,} of {n:,} windows complete" + self.remaining)
            if len(parts)==3 and parts[0]==b"TRACE" and parts[1].isdigit() and parts[2].isdigit():
                k,n = map(int,parts[1:])
                if getattr(self,"overlapping",False):
                    if self.bar.maximum()==0:
                        self.status.setText(f"RT + MATLAB   /   {k:,} of {n:,} transmissions")
                    continue
                self.bar.setRange(0,n)
                self.bar.setValue(k)
                self.status.setText(f"Sionna RT   /   {k:,} of {n:,} transmissions" if k<n else
                                    "Propagation complete   /   Starting MATLAB")
            if len(parts)==3 and parts[0]==b"STEP" and parts[1].isdigit() and parts[2].isdigit():
                k, n = map(int,parts[1:])
                self.bar.setRange(0,n)
                self.bar.setValue(k)
                self.status.setText(f"Recording   /   {k:,} of {n:,} steps   /   {self.path.name}" + self.remaining)

    def experiments(self):
        if not self.running():
            from viewer.study import Studies
            dialog = Studies(self,self.root,self.target())
            if dialog.exec() and dialog.selected:
                self.event_requested.emit(dialog.selected)
            dialog.deleteLater()

    def running(self):
        return self.process.state()!=QProcess.ProcessState.NotRunning

    def cancel(self):
        if self.running() and not self.cancelling:
            self.cancelling = True
            self.status.setText('Cancelling simulation…')
            self.process.closeWriteChannel()

    def busy(self, active):
        for widget in (self.run,self.reload,self.studies,self.open_input,self.resume_run,self.parameters,self.modules):
            widget.setEnabled(not active)
        self.bar.setVisible(active)

    def execute(self):
        if self.running() or not self.config:
            return
        selected = {role:box.currentData() for role,box in self.choices.items()}
        try:
            if selected:
                resolve(selected,self.config.get('graph'))
            elif self.input_kind!="sensors":
                self.system.config(self.config["threshold_m"])
            if self.config.get("schedule_id") and self.input_kind!="sensors" and self.fidelity.currentData()=="detailed":
                from radio.fidelity import capture_span
                capture_span(self.iq_events.text().strip() or None,self.seconds.value())
            self.root.mkdir(exist_ok=True,parents=True)
        except (ValueError,KeyError,TypeError,OSError) as exc:
            self.status.setText(str(exc))
            return
        name = self.config.get('schedule_id') or Path(self.scenario.currentData()).stem
        if self.config["jobs"] == "a03_people":
            name += "-" + self.storage.currentText()
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        self.path = self.root / f'{name}-{stamp}-{uuid4().hex[:6]}.sqlite'
        args = ['-B','-E','-s',str(ROOT/'src/main.py'),'--sensing',self.sensing.currentData()]
        for role, key in selected.items():
            args.extend(['--assign',f'{role}={key}'])
        if self.input_kind:
            args.extend(['--batch',self.input_kind,'--input',str(self.input_path),'--output',str(self.path)])
        else:
            args.extend(['--warehouse',self.scenario.currentData(),'--journal',str(self.path)])
        if self.input_kind=="sensors":
            args.extend(["--condition",self.condition.currentText()])
        else:
            self.physical_args(args)
        self.start_run(args)

    def resume_interactive(self):
        if self.running():
            return
        name,_ = QFileDialog.getOpenFileName(self,"Resume Interactive",str(self.root),
                                             "SQLite (*.sqlite *.db)")
        if not name:
            return
        path = Path(name)
        try:
            args = resume_arguments(path)
        except (ValueError,TypeError,KeyError,IndexError,OSError,sqlite3.Error,EOFError,
                AttributeError,OverflowError,RuntimeError,zlib.error) as exc:
            self.status.setText(str(exc))
            return
        self.path = path
        self.start_run(['-B','-E','-s',str(ROOT/'src/main.py'),*args])

    def start_run(self,args):
        if "--interactive" in args:
            location = self.target()
            if location and location.remote:
                args.extend(["--worker-target",location.host,"--reconnect","1"])
        self.remaining = ""
        self.overlapping = "--pipeline" in args
        args.extend(['--viewer-run', '--audit-run'])
        self.cancelling = False
        self.output.clear()
        self.fragment = b''
        self.bar.setRange(0,0)
        self.busy(True)
        self.open_result.setEnabled(False)
        self.status.setText('Running   /   ' + self.path.name)
        self.process.start(sys.executable,args)

    def physical_args(self,args):
        args.extend(['--start-s',str(self.start_s.value()),'--seconds',str(self.seconds.value())])
        if self.config['jobs'] == 'a03_people':
            args.extend(['--storage',self.storage.currentText()])
        if self.config.get('schedule_id'):
            if not self.input_kind:
                args.extend(['--schedule',self.config['schedule_id']])
            if self.fidelity.currentData()=="detailed":
                args.extend(["--fidelity","detailed","--cargo-material",self.cargo_material.currentText()])
                if self.iq_events.text().strip():
                    args.extend(["--iq-events",self.iq_events.text().strip()])
                if not self.input_kind and self.mode.currentData()=="interactive":
                    args.extend(["--brake-ticks",str(self.brake_ticks.value())])
            args.extend(["--system",self.system.config(self.config["threshold_m"])])
            for role,box in self.programs.items():
                if box.currentData():
                    args.extend(["--firmware" if role=="host" else "--"+role+"-firmware",box.currentData()])
            args.extend(["--baud",str(self.baud.value()),
                         "--frequency-model",self.frequency_model.currentData()])
            for key,box in self.rt_effects.items():
                if key in DIFFRACTION_OPTIONS and not self.rt_effects["diffraction"].isChecked():
                    continue
                if box.isChecked()!=DEFAULTS[key]:
                    args.append(flag(key,enabled=box.isChecked()))
            for key,spin in self.rt_numbers.items():
                if spin.value()!=DEFAULTS[key]:
                    args.extend([flag(key),str(spin.value())])
            if self.frequency_model.currentData()=="subband":
                args.extend(["--subbands",str(self.subbands.value())])
            if not self.input_kind and self.mode.currentData()=="interactive":
                args.extend(["--interactive","--physics","isaac","--actuation",self.actuation.currentData()])
                if self.concurrent_radio.isChecked():
                    args.extend(["--concurrent-radio","--rt-workers",str(self.rt_workers.value()),
                                 "--matlab-engines",str(self.engines.value()),
                                 "--matlab-batch-size",str(self.receive_size.currentData() or 1)])
            elif self.sensing.currentData()!="both":
                if self.parallel.currentData()=="serial":
                    args.append("--serial")
                else:
                    selected = self.parallel.currentData()
                    flag_name = "--time-parallel"
                    if selected=="window":
                        flag_name = "--window-parallel"
                    elif selected=="parallel" and self.system.period.value()>0 and self.system.independent():
                        flag_name = "--require-horizon"
                    args.extend([flag_name,"--matlab-engines",str(self.engines.value())])
                    width = self.receive_size.currentData() or (2 if self.system.period.value()>0 else 1)
                    args.extend(["--rt-workers",str(self.rt_workers.value()),"--matlab-batch-size",str(width)])
                    if self.pipeline.isChecked():
                        args.extend(["--pipeline","--async-storage"])
        elif self.config['jobs']=='a03_people':
            args.extend(['--matlab-engines',str(self.engines.value())])
        if self.radio.currentData() in ('5','9'):
            args.extend(['--dwm-channel',self.radio.currentData()])
            if self.gpu_fft.isChecked() and not self.gpu_fft.isHidden():
                args.append('--uwb-gpu')
        args.extend(['--channel','auto'])

    def process_error(self,error):
        if error == QProcess.ProcessError.FailedToStart:
            self.busy(False)
            self.status.setText(self.process.errorString())

    def finished(self,code,exit_status):
        self.busy(False)
        errors = bytes(self.process.readAllStandardError()).decode(errors='replace').strip()
        self.progress()
        output = self.output.decode(errors='replace')
        if self.cancelling and (code or not self.path.is_file()):
            self.status.setText('Simulation cancelled' + ('   /   Incomplete SQLite journal retained' if self.path.is_file() else ''))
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
