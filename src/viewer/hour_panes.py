"""Single ground-truth viewport with an on-demand replay renderer."""
from queue import Empty
from time import monotonic

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QComboBox, QLabel, QPushButton, QStackedWidget)

from environments.warehouse.hour import HOUR
from viewer.hour_camera import Overview, Video
from viewer.hour_remote import Location, Renderer
from viewer.hour_isaac import WIDTH, HEIGHT, RTC_SIZES, rtc_size


class Panes(QObject):
    closing = Signal(object)

    def __init__(self, viewer, bar, folder):
        super().__init__(viewer)
        self.viewer = viewer
        self.folder = folder
        self.location = Location()
        self.renderer = None
        self.pending = None
        self.streaming = False
        self.sequence = 0
        self.reset_stream()
        self.ready = self.swapped = False
        self.displayed = None
        self.mode = QComboBox()
        self.mode.addItems(['2D', '3D'])
        self.mode.setAccessibleName('Ground Truth projection')
        self.standard = QStackedWidget()
        self.model = Overview(viewer.map)
        self.standard.addWidget(viewer.map)
        self.standard.addWidget(self.model)
        self.mode.currentIndexChanged.connect(self.standard.setCurrentIndex)
        self.video = Video(viewer.map)
        for canvas in (viewer.map, self.model):
            canvas.picked.connect(self.focus)
        self.video.changed.connect(self.invalidate)
        self.large = QStackedWidget()
        self.large.addWidget(self.standard)
        self.large.addWidget(self.video)
        self.large.setMinimumSize(240, 155)
        self.retiring = None
        self.swap = QPushButton('Simple', self.large)
        self.swap.setFixedSize(104, 32)
        self.swap.clicked.connect(self.exchange)
        self.error = QLabel()
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setStyleSheet('color:#ab4027')
        self.error.hide()
        bar.addStretch()
        bar.addWidget(self.error)
        self.mode.setParent(self.large)
        self.mode.setFixedSize(74, 32)
        self.mode.move(10, 10)
        self.resolution = QComboBox(self.large)
        self.resolution.setAccessibleName('WebRTC resolution')
        self.resolution.setToolTip('WebRTC resolution')
        self.resolution.setFixedSize(180, 32)
        for width, height in RTC_SIZES:
            self.resolution.addItem(f'WebRTC  {width} × {height}', (width, height))
        self.resolution.setCurrentIndex(RTC_SIZES.index((WIDTH,HEIGHT)))
        self.resolution.currentIndexChanged.connect(self.resize_stream)
        self.resolution.hide()
        self.large.installEventFilter(self)
        self.large.currentChanged.connect(self.place_controls)
        self.place_controls()
        self.available = folder is not None and (folder/(viewer.scene.get('site','A03')+'_hour.usda')).is_file()
        self.swap.setEnabled(self.available)
        self.swap.setToolTip('Switch to Isaac Sim' if self.available else 'No saved USD scene')

    def eventFilter(self, obj, event):
        if obj is self.large and event.type() == QEvent.Resize:
            self.place_controls()
        return super().eventFilter(obj, event)

    def place_controls(self):
        self.mode.raise_()
        right = self.large.width() - 10
        self.swap.move(right - self.swap.width(), 10)
        self.swap.raise_()
        left = self.swap.x() - 6 - self.resolution.width()
        if left >= 10:
            self.resolution.move(left, 10)
        else:
            self.resolution.move(right - self.resolution.width(), self.swap.height() + 16)
        self.resolution.raise_()

    def resize_stream(self):
        if self.renderer and self.streaming and self.renderer.resizable:
            self.renderer.size = rtc_size(self.resolution.currentData())
            # Discard only replies requested before the resolution change.
            self.reset_stream()
            self.invalidate()

    def set_location(self, location):
        if location != self.location:
            self.release()
            self.location = location
            self.ensure_started()

    def set_visible(self, visible):
        self.large.setVisible(visible)
        self.swap.setVisible(visible)
        self.mode.setVisible(visible and not self.swapped)
        if visible:
            self.ensure_started()
        else:
            self.error.hide()
            self.release()

    def exchange(self):
        if self.swapped:
            self.stop()
        elif self.available:
            self.error.hide()
            self.swapped = True
            self.swap.setText('Isaac Sim')
            self.swap.setToolTip('Switch to Simple')
            self.mode.hide()
            self.large.setCurrentWidget(self.video)
            self.ensure_started()

    def focus(self, name):
        self.video.focus_on(name)
        self.model.focus_on(name)
        if not self.swapped:
            self.mode.setCurrentIndex(1)
        self.viewer.map.highlight = name
        self.viewer.map.update()
        self.invalidate()

    def reset_view(self):
        self.viewer.map.highlight = None
        self.viewer.map.update()
        self.model.reset()
        self.video.reset()
        self.invalidate()

    def invalidate(self):
        self.displayed = None

    def ensure_started(self):
        if not self.swapped or self.large.isHidden() or self.renderer:
            return
        if self.retiring and self.retiring.is_alive():
            self.video.message = 'Closing previous session…'
            self.video.update()
            return
        self.retiring = None
        self.renderer = Renderer(self.folder, self.location)
        if getattr(self.viewer, "run", None):
            self.renderer.assets = self.viewer.run["scene"].get("usd_assets")
        if self.viewer.scene.get("live_interval"):
            self.renderer.executed = self.viewer.scene
        self.renderer.size = rtc_size(self.resolution.currentData())
        self.resolution.setEnabled(False)
        self.resolution.setVisible(self.location.remote)
        self.place_controls()
        self.renderer.start()
        self.invalidate()
        self.video.begin(self.location.remote)
        self.video.message = "Preparing scene…"

    def release(self):
        self.resolution.hide()
        if self.renderer:
            self.renderer.close()
            self.retiring = self.renderer
            self.closing.emit(self.renderer)
        self.renderer = self.pending = self.video.frame = None
        if self.streaming:
            self.viewer.timer.setInterval(33)
        self.ready = self.streaming = False
        self.reset_stream()
        self.video.finish()
        self.viewer.last_tick = monotonic()

    def stop(self, reason=None):
        self.swapped = False
        self.release()
        self.large.setCurrentWidget(self.standard)
        self.mode.setVisible(not self.large.isHidden())
        self.swap.setText('Simple')
        self.swap.setToolTip('Switch to Isaac Sim' if self.available else 'No saved USD scene')
        if reason:
            self.error.setText('Isaac Sim disconnected')
            self.error.setToolTip(reason)
            self.error.show()

    def reset_stream(self):
        self.minimum = self.sequence + 1
        self.sent = None
        self.playhead = None

    def stream_tick(self):
        """Drive inputs independently. Only decoded images commit a replay time."""
        v = self.viewer
        now = monotonic()
        try:
            seq, t, target, pixels, stride = self.renderer.video.pop()
        except IndexError:
            pass
        else:
            if seq >= self.minimum:
                self.minimum = seq + 1
                if v.playing and t != v.t:
                    v.seek(t, pause=(t == v.duration or (not v.run and t == HOUR)), rendered=True)
                if v.t == t:
                    width, height = self.renderer.size
                    if stride < 3*width or len(pixels) < stride*height:
                        self.stop('Invalid WebRTC image size')
                        return True
                    image = QImage(pixels, width, height, stride, QImage.Format.Format_RGB888)
                    self.present(QPixmap.fromImage(image), (t, target))
        if not v.playing or self.video.preparing:
            self.playhead = v.t
        elif self.playhead is None:
            self.playhead = v.t
        else:
            limit = HOUR if not v.run and v.t < HOUR else v.duration
            self.playhead = min(limit, self.playhead + (now - v.last_tick)*v.speed.currentData())
        v.last_tick = now
        pose = self.playhead, self.video.camera(self.playhead)
        if self.sent != pose:
            self.sequence += 1
            self.sent = pose
            self.renderer.requests.put((self.sequence, *pose))
        return False

    def present(self, pixmap, pose):
        if self.video.frame is None:
            self.viewer.last_tick = monotonic()
        self.video.frame = pixmap
        if self.video.preparing:
            self.video.finish()
        self.video.update()
        self.displayed = pose

    def request(self, t, advance=False):
        self.pending = t, self.video.camera(t)
        self.advancing = advance
        self.renderer.requests.put(self.pending)

    def tick(self):
        """Process status and display the latest WebRTC image or a JPEG reply."""
        if not self.renderer:
            self.ensure_started()
            if not self.renderer:
                return not self.swapped or self.large.isHidden()
        v = self.viewer
        kind = result = None
        try:
            # A fast transfer must not leave a queue of outdated loading percentages.
            while True:
                kind, result = self.renderer.results.get_nowait()
                if kind not in ('loading', 'progress'):
                    break
        except Empty:
            pass
        if kind == 'error':
            self.stop(result)
            return True
        if kind == 'progress':
            self.video.detail = None
            self.video.stage = result
        if kind == 'loading':
            self.video.detail = result
        if kind == 'ready':
            self.streaming = result == 'WebRTC'
            self.resolution.setVisible(self.streaming and self.location.remote)
            self.resolution.setEnabled(bool(self.streaming and self.renderer.resizable))
            if self.streaming:
                self.viewer.timer.setInterval(16)
            self.video.detail = None
            self.video.stage = 4
            self.ready = True
            self.video.message = 'Preparing the scene and RTX shaders…'
            self.video.update()
        if self.video.preparing:
            self.video.update()
        if not self.ready:
            return False
        if self.streaming:
            return self.stream_tick()
        desired = v.t, self.video.camera()
        if kind == 'frame':
            if (self.advancing and v.playing and self.displayed == desired
                    and self.pending[1] == self.video.camera(self.pending[0])):
                # Commit the map, table and clock only when their camera frame arrives.
                t = self.pending[0]
                v.seek(t, pause=(t == v.duration or (not v.run and t == HOUR)), rendered=True)
                desired = t, self.video.camera()
            if self.pending[0] == desired[0]:
                pixmap = QPixmap()
                if not pixmap.loadFromData(result, 'JPEG'):
                    self.stop('Invalid camera image')
                    return True
                self.present(pixmap, self.pending)
            self.pending = None
        if self.pending is None and self.displayed != desired:
            self.request(v.t)
        return self.pending is None and self.displayed == desired
