"""Choose an existing recording without rebuilding the experiment."""
import os
from pathlib import Path
import sqlite3


from time import monotonic
from PySide6.QtCore import Qt, QSize, QPointF, QTimer
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QHBoxLayout,
                               QLabel, QMessageBox, QPushButton,
                               QStackedWidget, QVBoxLayout, QWidget)

from viewer.hour_remote import registered_targets


OUTPUTS = Path(__file__).resolve().parents[2] / 'outputs'
FORMATS = {'.mtr': 'Recorded run', '.sqlite': 'SQLite', '.sqlite3': 'SQLite', '.db': 'SQLite'}


def entries(root):
    from environments.warehouse.base import SITES, ORIGINAL
    replaced = {root/ORIGINAL[site] for key,site in SITES.items() if (root/key/'schedule.json').is_file()}
    if root/'a03_people/COL' in replaced:
        replaced.update({root/'a03_people/CTD',root/'a03_hour'})
    for path in sorted(root.rglob('*'), key=lambda p:(p.name=='schedule.json', p)):
        if path.name == 'schedule.json' and (path.parent / 'provenance.json').is_file():
            if path.parent in replaced:
                continue
            if path.parent.name in SITES:
                if not (path.parent/'run.sqlite').exists():
                    yield path, 'Warehouse schedule', path.parent.name
                continue
            yield path, 'Warehouse schedule', 'Motion only   /   ' + path.parent.relative_to(root).as_posix()
        elif path.suffix.lower() in FORMATS and path.is_file():
            name = path.relative_to(root).as_posix()
            base = path.name == 'run.sqlite' and path.parent.name in SITES
            if base:
                name = path.parent.name
            if path.suffix.lower() != '.mtr':
                from contextlib import closing
                from storage.journal import read_db
                try:
                    with closing(read_db(path)) as db:
                        ready = db.execute('SELECT summary IS NOT NULL FROM run').fetchone()
                        if not ready or db.execute('SELECT 1 FROM steps LIMIT 1').fetchone() is None:
                            continue
                        if not ready[0] and not base:
                            name = 'Partial   /   ' + name
                except sqlite3.Error:
                    continue
            yield path, FORMATS[path.suffix.lower()], name


def open_record(path):
    if path.name == 'schedule.json':
        from environments.warehouse.hour_export import load_hour
        from viewer.hour_view import HourViewer
        return HourViewer(load_hour(path.parent), path.parent)
    from viewer.desktop import Viewer
    if path.suffix.lower() == '.mtr':
        from viewer.studio import load_record
        return Viewer(load_record(path))
    from storage.journal import recording
    data = recording(path)
    try:
        if 'schedule' in data['scene']:
            from common.protocol import check, digest
            from environments.warehouse.people import schedule_folder, schedule_path
            from environments.warehouse.hour_export import load_hour
            from viewer.hour_view import HourViewer
            schedule = data['scene']['schedule']
            expected = data['scene']['schedule_hash']
            check(digest(schedule) == expected, "Damaged warehouse schedule")
            key = data['config'].get('schedule_id')
            folder = schedule_path(key) if key else schedule_folder(schedule['storage'])
            try:
                if digest(load_hour(folder)) != expected:
                    folder = None
            except (ValueError, KeyError, OSError, TypeError):
                folder = None
            if data["config"].get("interactive"):
                from storage.executed import executed
                schedule = executed(data["frames"].db,data["scene"],data["config"],len(data["frames"]))
            return HourViewer(schedule, folder, data)
        return Viewer(data)
    except BaseException:
        data['frames'].close()
        raise


STYLE = """
#shell {background:#f0f5f6; color:#133442; font:14px "Segoe UI";}
#system {background:#102e3c;}
#system QLabel {color:#d3e4eb; font:14px "Segoe UI";}
#system QLabel#name {color:white; font:bold 18px "Segoe UI";}
#system QPushButton, #system QComboBox {color:#f3fbfd; background:#203f4e;
 border:1px solid #436371; border-radius:5px; padding:6px 12px; font:14px "Segoe UI";}
#system QComboBox {padding-right:26px;}
QComboBox QAbstractItemView {color:#153846; background:white; selection-color:#12473e; selection-background-color:#cfeee8;}
#system QPushButton#nav {background:transparent; border:none; border-radius:0; padding:17px 13px;
 color:#b8ccd4; font:bold 13px "Segoe UI"; border-bottom:3px solid transparent;}
#system QPushButton#nav:checked {color:white; border-bottom:3px solid #50d4b4;}
#system QPushButton:hover, #system QPushButton#nav:hover {background:#28505d; color:white;}
#recordbar {background:white; border-bottom:1px solid #d8e4e8;}
#recordbar QLabel {color:#486570; font:14px "Segoe UI";}
#recordbar QLabel#section {color:#087460; font:bold 13px "Segoe UI";}
#recordbar QComboBox, #recordbar QPushButton {background:#f8fbfb; border:1px solid #bfd3d9;
 border-radius:6px; padding:6px 12px; color:#153d49; font:14px "Segoe UI";}
#recordbar QComboBox {padding-right:24px;}
#recordbar QPushButton:hover, #recordbar QComboBox:hover {border-color:#087460;}
#home QLabel#title {color:#133747; font:bold 30px "Segoe UI";}
#home QLabel, #empty {color:#526e79; font:15px "Segoe UI";}
#home QPushButton {background:white; border:1px solid #cfdee3; border-radius:12px;
 color:#163947; padding:18px 28px; text-align:left; font:bold 18px "Segoe UI";}
#home QPushButton:hover, #home QPushButton:focus {border:2px solid #148572; background:#f8fffd;}
"""


def page_icon(play):
    icon = QPixmap(56,56)
    icon.fill(Qt.GlobalColor.transparent)
    p = QPainter(icon)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    color = QColor('#087964' if play else '#285aa0')
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor('#dcf5ed' if play else '#e4effd'))
    p.drawRoundedRect(2,2,52,52,12,12)
    p.setBrush(color)
    if play:
        p.drawPolygon(QPolygonF([QPointF(23,18),QPointF(39,28),QPointF(23,38)]))
        p.setPen(QPen(color,2))
        p.drawArc(11,11,34,34,0,360*16)
    else:
        p.setPen(QPen(color,2))
        p.drawLine(19,19,37,28)
        p.drawLine(19,37,37,28)
        for x,y in ((19,19),(19,37),(37,28)):
            p.drawRoundedRect(x-5,y-5,10,10,2,2)
    p.end()
    return QIcon(icon)


class MediaButton(QPushButton):
    def __init__(self, action, callback):
        super().__init__()
        self.setFixedSize(38,34)
        self.setIconSize(QSize(20,20))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if action == 'Stop':
            self.setStyleSheet('QPushButton {padding:0; background:white; border:1px solid #b6cdd3; border-radius:6px;}'
                               'QPushButton:hover {background:#d7ece9;}')
        else:
            self.setStyleSheet('QPushButton {padding:0; background:#04796d; border:none; border-radius:6px;}'
                               'QPushButton:hover {background:#006457;}')
        self.set_action(action)
        self.clicked.connect(callback)

    def set_action(self, action):
        self.setToolTip(action)
        self.setAccessibleName(action)
        pixmap = QPixmap(60,60)
        pixmap.setDevicePixelRatio(3)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor('#1a4a54' if action == 'Stop' else 'white'))
        if action == 'Play':
            p.drawPolygon(QPolygonF([QPointF(5,2),QPointF(18,10),QPointF(5,18)]))
        elif action == 'Pause':
            for x in (4,12):
                p.drawRoundedRect(x,3,4,14,1,1)
        else:
            p.drawRoundedRect(4,4,12,12,1,1)
        p.end()
        self.setIcon(QIcon(pixmap))


class Selector(QComboBox):
    def __init__(self, refresh):
        super().__init__()
        self.refresh = refresh
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)

    def showPopup(self):
        self.refresh()
        super().showPopup()


class MainWindow(QWidget):
    def __init__(self, root=OUTPUTS):
        super().__init__()
        self.root = Path(root)
        self.setObjectName('shell')
        self.setStyleSheet(STYLE)
        self.setWindowTitle('Modular Twin')
        if not QFontDatabase.families() and 'WINDIR' in os.environ:
            for file in ('segoeui.ttf', 'segoeuib.ttf', 'consola.ttf', 'consolab.ttf', 'malgun.ttf'):
                QFontDatabase.addApplicationFont(str(Path(os.environ['WINDIR'])/'Fonts'/file))
        area = self.screen().availableGeometry()
        self.resize(min(1440,area.width()-44),min(900,area.height()-68))
        self.record = self.path = self.simulation = None
        self.targets = {}
        self.retiring = []
        self.transition = None
        self.target_name = 'Local'
        outer = QVBoxLayout(self)
        outer.setSpacing(0)
        outer.setContentsMargins(0,0,0,0)
        system = QWidget()
        system.setObjectName('system')
        bar = QHBoxLayout(system)
        bar.setContentsMargins(20,0,16,0)
        bar.setSpacing(9)
        brand = QLabel('Modular Twin')
        brand.setObjectName('name')
        bar.addWidget(brand)
        bar.addSpacing(18)
        self.nav = {}
        for title in ('Home','Replay','Simulate'):
            button = QPushButton(title.upper())
            button.setObjectName('nav')
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, name=title:self.navigate(name))
            self.nav[title] = button
            bar.addWidget(button)
        bar.addStretch()
        bar.addWidget(QLabel('Isaac Sim target'))
        self.target = Selector(self.refresh_targets)
        self.target.setMinimumWidth(153)
        self.target.setAccessibleName('Isaac Sim execution target')
        self.refresh_targets()
        self.target.activated.connect(self.select_target)
        bar.addWidget(self.target)
        outer.addWidget(system)
        self.pages = QStackedWidget()
        outer.addWidget(self.pages,1)
        self.home = QWidget()
        self.home.setObjectName('home')
        center = QVBoxLayout(self.home)
        center.setSpacing(14)
        center.addStretch(3)
        title = QLabel('Modular Twin')
        title.setObjectName('title')
        center.addWidget(title,0,Qt.AlignmentFlag.AlignHCenter)
        actions = QHBoxLayout()
        actions.setSpacing(20)
        actions.addStretch()
        for name, help_text in [('Replay','Review a saved recording'),('Simulate','Configure modules and run')]:
            column = QVBoxLayout()
            button = QPushButton('   '+name.upper())
            button.setIcon(page_icon(name=='Replay'))
            button.setIconSize(QSize(56,56))
            button.setFixedSize(285,110)
            button.clicked.connect(lambda checked=False,key=name:self.navigate(key))
            column.addWidget(button)
            column.addWidget(QLabel(help_text),0,Qt.AlignmentFlag.AlignHCenter)
            actions.addLayout(column)
        actions.addStretch()
        center.addSpacing(8)
        center.addLayout(actions)
        center.addStretch(4)
        self.pages.addWidget(self.home)
        self.replay = QWidget()
        self.replay_box = QVBoxLayout(self.replay)
        self.replay_box.setSpacing(0)
        self.replay_box.setContentsMargins(0,0,0,0)
        recordbar = QWidget()
        recordbar.setObjectName('recordbar')
        line = QHBoxLayout(recordbar)
        line.setContentsMargins(18,9,18,9)
        line.setSpacing(12)
        label = QLabel('REPLAY')
        label.setObjectName('section')
        line.addWidget(label)
        self.records = Selector(self.refresh_records)
        self.records.setMinimumWidth(355)
        self.records.setAccessibleName('Local replay recording')
        self.records.activated.connect(self.select_record)
        line.addWidget(self.records)
        browse = QPushButton('Browse…')
        browse.clicked.connect(self.browse)
        line.addWidget(browse)
        events = QPushButton("Events")
        events.clicked.connect(self.studies)
        line.addWidget(events)
        line.addStretch()
        self.description = QLabel()
        self.description.setTextFormat(Qt.TextFormat.PlainText)
        line.addWidget(self.description)
        self.replay_box.addWidget(recordbar)
        self.empty = QLabel('Select a local recording above or browse for a file.')
        self.empty.setObjectName('empty')
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.replay_box.addWidget(self.empty,1)
        self.pages.addWidget(self.replay)
        self.display_page('Home')

    @property
    def panes(self):
        return getattr(self.record, 'panes', None)

    def track_renderer(self, thread):
        self.retiring = [old for old in self.retiring if old.is_alive()]
        self.retiring.append(thread)

    def sim_running(self):
        return self.simulation is not None and self.simulation.running()

    def replay_running(self):
        if not self.record or self.pages.currentWidget() != self.replay:
            return False
        if self.panes:
            return self.record.playing or self.panes.swapped
        return self.record.timer.isActive()

    def confirm_exit(self, activity):
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle('Leave ' + activity + '?')
        box.setText('Leaving now will cancel the current ' + activity.lower() + '.')
        stay = box.addButton('Stay', QMessageBox.ButtonRole.RejectRole)
        leave = box.addButton('Cancel and leave', QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(stay)
        box.setEscapeButton(stay)
        box.exec()
        return box.clickedButton() == leave

    def leave(self, callback):
        if self.transition is not None:
            return
        replay = self.replay_running()
        simulation = self.sim_running()
        if replay:
            self.record.timer.stop()
        if (replay or simulation) and not self.confirm_exit('Replay' if replay else 'Simulation'):
            if replay:
                if self.panes:
                    self.record.last_tick = monotonic()
                else:
                    self.record.last = monotonic()
                self.record.timer.start()
            self.refresh_records()
            return
        if simulation:
            self.simulation.cancel()
        if replay:
            if self.panes:
                self.panes.stop()
                self.record.timer.start()
            self.record.seek(0)
        self.transition = callback
        self.finish_transition()

    def finish_transition(self):
        self.retiring = [thread for thread in self.retiring if thread.is_alive()]
        if self.sim_running() or self.retiring:
            self.setEnabled(False)
            self.setWindowTitle('Modular Twin  /  Stopping…')
            QTimer.singleShot(80, self.finish_transition)
            return
        self.setWindowTitle('Modular Twin')
        self.setEnabled(True)
        callback, self.transition = self.transition, None
        callback()

    def navigate(self, name):
        current = self.pages.currentWidget()
        for key, page in [('Home',self.home), ('Replay',self.replay), ('Simulate',self.simulation)]:
            self.nav[key].setChecked(page == current)
            if page == current:
                current_name = key
        if current_name != name:
            self.leave(lambda: self.display_page(name))

    def display_page(self, name):
        if name == 'Simulate' and not self.simulation:
            from viewer.simulate import Simulation
            self.simulation = Simulation(self.root)
            self.simulation.target = lambda:self.targets[self.target_name]
            self.simulation.open_requested.connect(self.load)
            self.simulation.event_requested.connect(self.open_event)
            self.pages.addWidget(self.simulation)
        if name == 'Replay':
            self.refresh_records()
        self.pages.setCurrentWidget({'Home':self.home, 'Replay':self.replay, 'Simulate':self.simulation}[name])
        for key, button in self.nav.items():
            button.setChecked(key==name)

    def refresh_targets(self):
        self.target.clear()
        for name, location in registered_targets():
            self.targets.setdefault(name,location)
            self.target.addItem(name)
        if self.target.findText(self.target_name)<0:
            self.target.addItem(self.target_name)
        self.target.setCurrentText(self.target_name)

    def select_target(self, index):
        self.target_name = self.target.itemText(index)
        if self.panes:
            self.panes.set_location(self.targets[self.target_name])

    def refresh_records(self):
        self.records.clear()
        self.records.addItem('Select recording…')
        for path, kind, name in entries(self.root):
            self.records.addItem(name, str(path))
            self.records.setItemData(self.records.count()-1, f'{kind}   /   {path}', Qt.ItemDataRole.ToolTipRole)
        if self.record is not None and self.path is None:
            self.records.addItem('Current run')
            self.records.setCurrentIndex(self.records.count()-1)
        elif self.path:
            index = self.records.findData(str(self.path))
            if index < 0:
                self.records.addItem(self.path.parent.name if self.path.name=='schedule.json' else self.path.name,
                                     str(self.path))
                index = self.records.count()-1
            self.records.setCurrentIndex(index)

    def select_record(self,index):
        value = self.records.itemData(index)
        if value:
            self.load(Path(value))
        else:
            self.refresh_records()

    def browse(self):
        path, _ = QFileDialog.getOpenFileName(self,'Open local recording',str(self.root),
                         'Recordings (schedule.json *.mtr *.db *.sqlite *.sqlite3)')
        if path:
            self.load(Path(path))

    def studies(self):
        from viewer.study import Studies
        dialog = Studies(self,self.root,readonly=True)
        if dialog.exec() and dialog.selected:
            self.open_event(dialog.selected)
        dialog.deleteLater()

    def open_event(self,info):
        path = Path(info["source"]).resolve()
        def show_event():
            if path!=self.path:
                self.open_path(path)
            if self.path!=path or not getattr(self.record,"has_links",False):
                return
            self.display_page("Replay")
            view = self.record
            e = info["episode"]
            view.condition.setCurrentIndex(view.condition.findData(info["condition"]))
            view.seek(view.begin+e["start_ns"]/1e9)
            truck,person = e["pair"].split("/")
            view.panes.model.focus_on(person)
            view.map.highlight = person
            view.map.update()
            device,tag = "forklift"+truck[1:],"worker"+person[1:]
            view.sensors.device.setCurrentIndex(view.sensors.device.findData(device))
            view.sensors.module.setCurrentIndex(0)
            index = next((i for i,(a,b) in enumerate(view.pair_keys)
                          if a.startswith(device+"_") and b==tag),-1)
            view.pair.setCurrentIndex(index)
            self.description.setText(f'{truck} / {person}   ·   {e["outcome"]}   ·   {e["minimum_m"]:.3f} m')
        if path==self.path and self.pages.currentWidget()==self.replay:
            show_event()
        else:
            self.leave(show_event)

    def load(self,path):
        path = Path(path).resolve()
        if path == self.path:
            self.navigate('Replay')
            return
        self.leave(lambda: self.open_path(path))

    def open_path(self, path):
        try:
            record = open_record(path)
        except (ValueError, KeyError, OSError, ImportError, TypeError, RuntimeError,
                sqlite3.Error, EOFError, IndexError) as exc:
            self.refresh_records()
            QMessageBox.warning(self,'Cannot open recording',str(exc))
            return
        self.install(record,path)

    def install(self,record,path):
        if self.record:
            self.replay_box.removeWidget(self.record)
            self.record.close()
            self.record.deleteLater()
        self.record, self.path = record, path
        self.empty.hide()
        self.description.setText(record.description)
        if self.panes:
            self.panes.set_location(self.targets[self.target_name])
            self.panes.closing.connect(self.track_renderer)
        self.replay_box.addWidget(record,1)
        record.show()
        self.display_page('Replay')

    def closeEvent(self,event):
        if self.transition is not None:
            event.ignore()
            return
        if self.sim_running() or self.replay_running() or any(t.is_alive() for t in self.retiring):
            event.ignore()
            self.leave(lambda: QTimer.singleShot(0, self.close))
            return
        if self.record:
            self.record.close()
        super().closeEvent(event)


def show(factory=None, path=None):
    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    if factory:
        window.install(factory(), Path(path).resolve() if path else None)
    window.show()
    app.exec()
