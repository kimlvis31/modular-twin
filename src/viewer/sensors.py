"""Time-aligned display of reports delivered to the simulated server."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QHeaderView,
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
        self.inputs = list(inputs_for(data['frames'], data['config']['rate_hz'])) if data else []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        self.setMinimumWidth(220)
        title = QLabel('Sensors   /   UWB')
        title.setStyleSheet('font-weight:bold;padding:6px 8px;background:#e3ecef;')
        layout.addWidget(title)
        self.clock = QLabel()
        self.clock.setStyleSheet('font:13px Consolas;padding:2px 6px;')
        self.clock.setWordWrap(True)
        layout.addWidget(self.clock)
        self.table = SensorTable(0, 2)
        self.table.setHorizontalHeaderLabels(('Field','Value'))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(30)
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
        self.selection = None
        self.present(None)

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
            self.empty.setText('No sensor data in Full plan' if self.inputs else
                               'No server observations in this recording')
            return
        now, snapshot = self.inputs[index]
        rows = snapshot[key]
        stale = {tuple(d['pair']) for d in decisions if d.get('stale')}
        new = sum(r.get('read_ns') == now for r in rows)
        self.clock.setText(f'Server time   {now} ns     ·     {new} new')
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
            fields = (' ↔ '.join(pair), state, r.get('range_m'), measured, r.get('completed_ns'),
                      r.get('available_ns'), read, age, r.get('obs_id'))
            for j,value in enumerate(fields):
                row = i*len(self.columns)+j
                if not self.table.item(row,0):
                    self.table.setItem(row,0,QTableWidgetItem(self.columns[j]))
                cell = self.table.item(row,1)
                if cell is None:
                    cell = QTableWidgetItem()
                    self.table.setItem(row,1,cell)
                text = '—' if value is None else str(value)
                cell.setText(text)
                cell.setToolTip(text)
                if j in (2,3,4,5,6,7):
                    cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if j == 0:
                    for column in (0,1):
                        self.table.item(row,column).setBackground(QColor('#d8ece9'))
                if j == 1:
                    cell.setForeground(QColor({'New':'#007764','Stale':'#ac4812'}.get(state,'#48647a')))

    def showEvent(self, event):
        super().showEvent(event)
        if self.selection:
            self.present(*self.selection)
