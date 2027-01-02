"""One set of global providers and independently selected applications."""
import json
from PySide6.QtWidgets import (QWidget,QFormLayout,QComboBox,QSpinBox,QDoubleSpinBox,
                               QLabel,QCheckBox,QLineEdit)
from core.domains import catalog,PROFILES,DEFAULT


class SystemForm(QWidget):
    def __init__(self):
        super().__init__()
        form = QFormLayout(self)
        form.setContentsMargins(0,0,0,0)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.form = form
        def heading(title):
            widget = QLabel(title)
            widget.setObjectName("section")
            form.addRow(widget)
        def choices(title,items,selected):
            box = QComboBox()
            for key in items:
                box.addItem(key.replace("_"," ").title(),key)
            box.setCurrentIndex(box.findData(selected))
            form.addRow(title,box)
            return box
        def spin(title,value,limit,units):
            box = QSpinBox()
            box.setRange(0,limit)
            box.setSuffix(units)
            box.setValue(value)
            form.addRow(title,box)
            return box
        self.apps = {g:choices(g.title(),catalog("modules",g),"baseline")
                     for g in ("controller","server")}
        heading("HARDWARE & CONNECTIONS")
        self.profiles = {g:choices({"network":"Access point","uwb":"UWB board"}.get(g,g.title()),
                                     catalog("hardware",g),key) for g,key in PROFILES.items()}
        self.port = QComboBox()
        form.addRow("Anchor port",self.port)
        def ports():
            self.port.clear()
            card = catalog("hardware","uwb")[self.profiles["uwb"].currentData()].metadata
            for key in card["ports"]:
                self.port.addItem({"uart":"Direct UART","J9":"J9 · USB to UART","J20":"J20 · Native USB"}.get(key,key),key)
        self.profiles["uwb"].currentIndexChanged.connect(ports)
        ports()
        self.init = QCheckBox("Initialize wired interfaces")
        self.init.setChecked(True)
        form.addRow(self.init)
        self.overrides = QLineEdit()
        self.overrides.setPlaceholderText('Optional JSON by anchor ID')
        self.overrides.setToolTip('Example  {"forklift1_a2":{"port":"J20","index":2}}')
        form.addRow("Port overrides",self.overrides)
        heading("SIMULATION ENGINES")
        self.backends = {}
        for g,title in zip(DEFAULT,["Physical world","RF propagation","UWB transceiver","UWB MCU",
                                    "Wired link","Controller","Wi-Fi","Server","Actuation"],strict=True):
            self.backends[g] = choices(title,catalog("engines",g),DEFAULT[g])
        self.backends["physical"].setEnabled(False)
        self.backends["physical"].setToolTip("Selected by the motion source")
        heading("WI-FI / SHARED ACCESS POINT")
        self.bps = spin("Bandwidth",100,1000," Mbps")
        self.bps.setMinimum(1)
        self.delay = spin("Latency",3000,10000000," µs")
        self.jitter = spin("Jitter",0,10000000," µs")
        self.loss = QDoubleSpinBox()
        self.loss.setRange(0,100)
        self.loss.setSuffix(" %")
        form.addRow("Packet loss",self.loss)
        heading("APPLICATION SETTINGS")
        self.period = spin("Grant period",3,36000," windows")
        self.period.setSpecialValueText("Server feedback")
        self.local = QCheckBox("Controller handles braking")
        form.addRow(self.local)
        self.command = QCheckBox("Enable vehicle commands")
        self.command.setChecked(True)
        form.addRow(self.command)
        self.extra = QLineEdit()
        self.extra.setPlaceholderText("Additional application JSON")
        form.addRow("Options",self.extra)

    def motion(self,live):
        physical = self.backends["physical"]
        key = "isaac_sim" if live else "recorded"
        if physical.currentData()!=key:
            physical.setCurrentIndex(physical.findData(key))
            act = self.backends["actuation"]
            act.setCurrentIndex(act.findData("isaac_sim" if live else "simple"))
        self.backends["actuation"].setEnabled(live)

    def config(self,threshold):
        options = json.loads(self.extra.text() or "{}")
        connections = json.loads(self.overrides.text() or "{}")
        if not isinstance(options,dict) or not isinstance(connections,dict):
            raise ValueError("Options and connections must be JSON objects")
        options.update(period_windows=self.period.value(),initialize_ports=self.init.isChecked(),
                       vehicle_commands=self.command.isChecked())
        if self.local.isChecked():
            options.setdefault("local_brake_m",threshold)
        return json.dumps(dict(modules={k:b.currentData() for k,b in self.apps.items()},
            engines={k:b.currentData() for k,b in self.backends.items()},
            profiles={k:b.currentData() for k,b in self.profiles.items()},
            interface=self.port.currentData(),options=options,connections=connections,
            wifi=dict(bps=self.bps.value()*1000000,latency_ns=self.delay.value()*1000,
                      jitter_ns=self.jitter.value()*1000,loss=self.loss.value()/100)),separators=(",",":"))

    def independent(self):
        from core.domains import provider,program
        try:
            cfg = json.loads(self.config(0))
            adapter = program("controller",cfg["modules"]["controller"])._import("adapter").Adapter
            return (getattr(adapter,"independent",lambda _:False)(cfg["options"]) and
                    provider("wired",cfg["engines"]["wired"]).independent(cfg))
        except (ValueError,KeyError,AttributeError,TypeError):
            return False
