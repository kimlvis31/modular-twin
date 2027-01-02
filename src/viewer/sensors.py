"""Time-aligned display of reports delivered to the simulated server."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QHeaderView,
                               QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from storage.readings import inputs_for


class SensorTable(QTableWidget):
    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy) and self.currentItem():
            QApplication.clipboard().setText(self.currentItem().text())
        else:
            super().keyPressEvent(event)


class Sensors(QWidget):
    columns = ('Pair', 'State', 'Range (m)', 'Measured (ns)', 'Completed (ns)',
               'Available (ns)', 'Read (ns)', 'Age (ns)', 'Observation')

    def __init__(self, data=None):
        super().__init__()
        self.setAccessibleName('Sensors')
        frames = data['frames'] if data else []
        self.frames = frames
        self.inputs = frames if hasattr(frames,'inputs') or not frames else list(
            inputs_for(frames, data['config']['rate_hz']))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        self.setMinimumWidth(220)
        title = QLabel('Sensors')
        title.setStyleSheet('font-weight:bold;padding:6px 8px;background:#e3ecef;')
        layout.addWidget(title)
        # A link has two endpoints. Group both by the physical object, without
        # changing which radio reported the measurement to the server.
        self.modules = dict(data.get('scene',{}).get('radio_scene',{}).get('modules',{})) if data else {}
        if frames:
            for condition in frames[0]['results'].values():
                for d in condition['decisions']:
                    for radio in d['pair']:
                        if radio not in self.modules:
                            name = 'Anchor 1' if radio.startswith('forklift') else 'Tag 1'
                            self.modules[radio] = dict(device=radio,name=name)
        self.sources = {}
        for radio, info in self.modules.items():
            self.sources.setdefault(info['device'],{})[radio] = info['name']
        if data and data.get("config",{}).get("system"):
            for name,items in self.sources.items():
                if name.startswith("forklift"):
                    items.update({"@controller":"Controller","@wire":"UART / USB","@wifi":"Wi-Fi",
                                  "@vehicle":"Vehicle control"})
                items["@firmware"] = "Firmware events"
            self.sources["Access Point"] = {"@access":"Wi-Fi packets"}
            self.sources["Server"] = {"@server":"Server events"}
        self.device = QComboBox()
        self.device.setAccessibleName('Physical object')
        self.device.setToolTip('Select a forklift or worker')
        self.device.addItem('All objects',None)
        for device in sorted(self.sources,key=lambda k:(k in ("Server","Access Point"),k.rstrip("0123456789"),int(k[len(k.rstrip("0123456789")):] or 0))):
            self.device.addItem(device.replace('forklift','Forklift ').replace('worker','Worker '),device)
        self.module = QComboBox()
        self.module.setAccessibleName('Mounted module')
        self.module.setToolTip('Select a module mounted on this object')
        layout.addWidget(self.device)
        layout.addWidget(self.module)
        self.device.setVisible(bool(self.sources))
        self.module.setVisible(bool(self.sources))
        self.device.currentIndexChanged.connect(self.choose_device)
        self.module.currentIndexChanged.connect(self.apply_filter)
        self.clock = QLabel()
        self.clock.setStyleSheet('font:13px Consolas;padding:2px 6px;')
        self.clock.setWordWrap(True)
        layout.addWidget(self.clock)
        self.table = SensorTable(0, 2)
        self.table.setHorizontalHeaderLabels(('Field','Value'))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setWordWrap(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.setStyleSheet('QTableWidget {font:13px Consolas;} '
                                 'QTableWidget::item {padding:0 4px;} '
                                 'QHeaderView::section {padding:4px;}')
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setMinimumHeight(64)
        self.table.setMinimumWidth(0)
        self.table.setToolTip('Elapsed simulation time in nanoseconds. Select a cell and press Ctrl+C to copy.')
        layout.addWidget(self.table,1)
        self.empty = QLabel('No server observations in this recording')
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setMinimumHeight(55)
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet('background:#e3ecef;color:#385867;border-radius:5px')
        layout.addWidget(self.empty,1)
        self.no_data = 'No server observations in this recording'
        self.selection = None
        self.device.setCurrentIndex(1 if self.sources else 0)
        self.present(None)

    def choose_device(self):
        device = self.device.currentData()
        self.module.blockSignals(True)
        self.module.clear()
        if device is None or len(self.sources[device]) != 1:
            self.module.addItem('All modules',None)
        for source,name in self.sources.get(device,{}).items():
            self.module.addItem(name,source)
        if self.module.count() > 1:
            self.module.setCurrentIndex(1)
        self.module.setEnabled(device is not None)
        self.module.blockSignals(False)
        self.apply_filter()

    def apply_filter(self):
        self.table.verticalScrollBar().setValue(0)
        self.table.clearSelection()
        if self.selection:
            self.present(*self.selection)

    def pair_name(self, pair):
        def endpoint(key):
            info = self.modules.get(key)
            if info is None:
                return key
            body = info['device'].replace('forklift','F').replace('worker','P')
            return f"{body} {info['name']}"
        return ' ↔ '.join(map(endpoint,pair))

    def present(self, index, key=None, decisions=()):
        self.selection = index, key, decisions
        if self.isHidden():
            return
        valid = index is not None and bool(self.inputs)
        self.clock.setVisible(valid)
        self.empty.setVisible(not valid)
        self.table.setVisible(valid)
        if not valid:
            self.clock.clear()
            self.table.setRowCount(0)
            self.empty.setText((key or 'No sensor data in Full plan') if self.inputs else
                               self.no_data)
            return
        now, snapshot = (self.inputs.inputs(index) if hasattr(self.inputs,'inputs') else self.inputs[index])
        device, source = self.device.currentData(), self.module.currentData()
        if source and source.startswith("@"):
            self.present_events(index,key,device,source)
            return
        rows = snapshot[key]
        if device is not None:
            ids = {source} if source is not None else self.sources[device].keys()
            rows = [r for r in rows if not ids.isdisjoint(r['pair'])]
        if not rows:
            self.table.setRowCount(0)
            self.table.hide()
            self.empty.setText('No reports for this module')
            self.empty.show()
        stale = {tuple(d['pair']) for d in decisions if d.get('stale')}
        new = sum(r.get('read_ns') == now for r in rows)
        self.clock.setText(f'Server time   {now} ns     ·     {new} new' if now else
                           'Server time   0 ns   ·   Press Play for the first report')
        self.table.setRowCount(len(rows)*len(self.columns))
        for i, r in enumerate(rows):
            pair = tuple(r['pair'])
            measured = r.get('measured_ns')
            read = r.get('read_ns')
            age = now-measured if measured is not None else None
            if read == now:
                state = 'New' if measured is not None else 'ID only'
                if pair in stale:
                    state = 'New, stale'
            elif pair in stale:
                state = 'Stale'
            elif read is not None:
                state = 'Held'
            elif measured is not None:
                state = 'Partial'
            else:
                state = 'No data'
            fields = (self.pair_name(pair), state, r.get('range_m'), measured, r.get('completed_ns'),
                      r.get('available_ns'), read, age, r.get('obs_id'))
            if "serial" in r:
                fields = (self.pair_name(pair),"Serial",None,None,None,r["available_ns"],read,None,r["obs_id"])
            for j,value in enumerate(fields):
                row = i*len(self.columns)+j
                if not self.table.item(row,0):
                    self.table.setItem(row,0,QTableWidgetItem(self.columns[j]))
                cell = self.table.item(row,1)
                if cell is None:
                    cell = QTableWidgetItem()
                    self.table.setItem(row,1,cell)
                text = '—' if value is None else str(value)
                if "serial" in r and j==8:
                    text += "  " + r["serial"] + "  " + str(r["decoded"])
                cell.setText(text)
                cell.setToolTip(text)
                if j in (2,3,4,5,6,7):
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if j == 0:
                    for column in (0,1):
                        self.table.item(row,column).setBackground(QColor('#d8ece9'))
                if j == 1:
                    cell.setForeground(QColor({'New':'#007764','Stale':'#ac4812'}.get(state,'#48647a')))

    def present_events(self,index,key,device,source):
        result = self.frames[index]["results"][key]
        events = result.get("system_events",[])
        if source=="@wifi":
            events = [e for e in events if e["kind"]=="wifi" and
                      device in (e["packet"]["source"],e["packet"]["target"])]
        elif source=="@access":
            events = [e for e in events if e["kind"]=="wifi"]
        elif source=="@server":
            events = [e for e in events if e["device"]=="server"]
        elif source=="@controller":
            events = [e for e in events if e["device"]==device and e["kind"]=="dispatch"]
        elif source=="@vehicle":
            events = [e for e in events if e["kind"]=="actuation" and e["device"]==device]
        elif source=="@wire":
            events = [e for e in result["serial"] if e["host"]==device]
        else:
            events = [e for e in result["events"] if e["device"] in self.sources[device]]
        rows = []
        for event in sorted(events,key=lambda x:x["ns"]):
            packet = event.get("packet",{})
            if not isinstance(packet,dict):
                packet = {"packet_seq":packet}
            fields = dict(event,**{k:v for k,v in packet.items() if k not in event})
            rows.extend((k,str(v)) for k,v in fields.items() if k!="packet" and v is not None)
        self.clock.setText(f"{self.module.currentText()}   /   {len(events)} events in this interval")
        self.table.clearContents()
        self.table.setRowCount(len(rows))
        self.table.setVisible(bool(rows))
        self.empty.setVisible(not rows)
        self.empty.setText("No events in this interval")
        for i,(name,value) in enumerate(rows):
            for col,text in enumerate((name,value)):
                cell = QTableWidgetItem(text)
                cell.setToolTip(text)
                if name=="id":
                    cell.setBackground(QColor("#d8ece9"))
                self.table.setItem(i,col,cell)

    def showEvent(self, event):
        super().showEvent(event)
        if self.selection:
            self.present(*self.selection)
