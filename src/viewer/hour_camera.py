"""Orthographic warehouse overview and interactive camera controls."""
from time import monotonic
from math import sin, cos, radians, hypot

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QWidget

from environments.warehouse.hour import pose_at
from environments.warehouse.hour_export import load_pose


def clamp(x, lo, hi):
    return max(lo, min(x, hi))


class CameraCanvas(QWidget):
    changed = Signal()
    picked = Signal(str)

    def __init__(self, model):
        super().__init__()
        self.model = model
        self.drag = None
        self.hits = {}
        self.tags = {}
        self.bounds = {}
        self.reset()
        self.setMinimumSize(160, 100)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def reset(self):
        site=self.model.scene.get('site')
        self.orbit = {'A02':(87.5,51.8,0.,58.,180.),'A05':(32.,48.,0.,82.,86.)}.get(site,(48.95,34.1,0.,58.,110.))
        self.follow = None
        self.update()

    def focus_on(self, name):
        self.follow = name
        self.orbit = (*self.position(name), 30., 62., 10.)
        self.update()

    def position(self, name, t=None):
        scene = self.model.scene
        track = scene['tracks'].get(name) or scene['people'][name]
        return pose_at(track, self.model.t if t is None else t)[:2]

    def camera(self, t=None):
        if self.follow:
            position = (*self.position(self.follow, t), *self.orbit[2:])
            if t is not None:
                return position
            self.orbit = position
        return self.orbit

    def mousePressEvent(self, e):
        self.drag = e.position(), self.camera(), e.button()

    def mouseMoveEvent(self, e):
        if self.drag is None:
            return
        start, (x, y, a, b, d), button = self.drag
        delta = e.position() - start
        if delta.manhattanLength() < 4:
            return
        if button == Qt.MouseButton.LeftButton:
            a = (a - delta.x() * .4) % 360
            b = clamp(b + delta.y() * .35, 5., 89.)
        else:
            unit = d * 1.125 / max(1, min(self.width(), self.height()*1.6))
            dx, dy = -delta.x()*unit, delta.y()*unit/max(.15, sin(radians(b)))
            x = clamp(x + dx*cos(radians(a)) - dy*sin(radians(a)), 0, self.model.w)
            y = clamp(y + dx*sin(radians(a)) + dy*cos(radians(a)), 0, self.model.h)
            self.follow = None
        self.orbit = (x, y, a, b, d)
        self.update()
        self.changed.emit()

    def mouseReleaseEvent(self, e):
        if self.drag and (e.position() - self.drag[0]).manhattanLength() < 4:
            pick(self, e.position())
        self.drag = None

    def wheelEvent(self, e):
        x, y, a, b, d = self.camera()
        self.orbit = (x, y, a, b, clamp(d * .82**(e.angleDelta().y()/120), 1., 255.))
        self.update()
        self.changed.emit()


def pick(canvas, point):
    hits = [(hypot(p.x()-point.x(), p.y()-point.y()), name) for name, p in canvas.hits.items()]
    if hits and min(hits)[0] <= 7:
        canvas.picked.emit(min(hits)[1])
        return
    for name, tag in canvas.tags.items():
        if tag.contains(point):
            canvas.picked.emit(name)
            return
    candidates = [(distance, name) for distance,name in hits
                  if distance <= 15 or (name in getattr(canvas,'bounds',{})
                                        and canvas.bounds[name].contains(point))]
    if candidates:
        canvas.picked.emit(min(candidates)[1])


class Video(CameraCanvas):
    preparing = False
    stage = 0

    def begin(self, remote):
        self.preparing = True
        self.detail = None
        self.started = monotonic()
        self.stage = 0
        self.stages = ('Starting renderer', 'Connecting to renderer',
                       'Transferring scene' if remote else 'Checking local scene',
                       'Loading Isaac Sim', 'Rendering first frame')
        self.update()

    def finish(self):
        self.preparing = False
        self.stage = 5 if self.frame is not None else 0
        self.update()

    def draw_progress(self, p):
        elapsed = monotonic() - self.started
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        size = min(96, max(32, self.height() - 92))
        x, y = self.width()/2, self.height()/2-23
        ring = QRectF(x-size/2, y-size/2, size, size)
        pen = QPen(QColor('#345764'), 6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawEllipse(ring)
        pen.setColor(QColor('#5be3c6'))
        p.setPen(pen)
        label, loaded, total = self.detail or (self.stages[self.stage], None, None)
        elapsed_text = f'{int(elapsed)//60:02}:{int(elapsed)%60:02}'
        if total and 0 <= loaded <= total:
            p.drawArc(ring, 90*16, -round(360*16*loaded/total))
            value = f'{loaded}/{total}' if label == 'Loading USD files' else f'{100*loaded//total}%'
            caption = 'Elapsed   ' + elapsed_text
        else:
            p.drawArc(ring, int((90 - 180*elapsed)*16), -100*16)
            value = elapsed_text
            caption = 'Elapsed time'
        p.setPen(QColor('#ffffff'))
        font = p.font()
        font.setBold(True)
        font.setPixelSize(max(10, int(size*min(.22, 1.12/len(value)))))
        p.setFont(font)
        p.drawText(ring, Qt.AlignmentFlag.AlignCenter, value)
        font.setPixelSize(14)
        p.setFont(font)
        p.drawText(QRectF(0,ring.bottom()+9,self.width(),20), Qt.AlignmentFlag.AlignCenter,
                   label)
        font.setBold(False)
        font.setPixelSize(13)
        p.setFont(font)
        p.setPen(QColor('#accecf'))
        p.drawText(QRectF(0,ring.bottom()+30,self.width(),18), Qt.AlignmentFlag.AlignCenter,
                   caption)

    frame = None
    message = 'Starting Isaac Sim…'

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor('#153540'))
        if self.preparing:
            self.draw_progress(p)
        elif self.frame is not None:
            size = self.frame.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap((self.width()-size.width())//2, (self.height()-size.height())//2,
                         size.width(), size.height(), self.frame)
        else:
            p.setPen(QColor('#e8faf7'))
            p.drawText(self.rect().adjusted(10, 6, -10, -6),
                       Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.message)
        p.end()


class Overview(CameraCanvas):
    """Project the floor and shaded 3D solids with a shared orbit camera."""
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor('#193d49'))
        cx, cy, yaw, pitch, distance = self.camera()
        ca, sa = cos(radians(yaw)), sin(radians(yaw))
        cb, sb = cos(radians(pitch)), sin(radians(pitch))
        scale = min(self.width(), self.height()*1.6) / (distance*1.125)
        def point(x, y, z=0):
            u, v = x-cx, y-cy
            return QPointF(self.width()/2 + scale*(u*ca+v*sa),
                           self.height()/2 - scale*((-u*sa+v*ca)*sb+(z-.9)*cb))
        origin = point(0, self.model.h)
        p.setTransform(QTransform(scale*ca, scale*sa*sb, -scale*sa, scale*ca*sb,
                                  origin.x(), origin.y()))
        p.drawPixmap(QRectF(0, 0, self.model.w, self.model.h), self.model.floor, QRectF(self.model.floor.rect()))
        p.resetTransform()
        faces, labels = [], []
        self.hits = {}
        self.tags = {}
        self.bounds = {}
        def box(dx, dy, bottom, length, width, height, color):
            corners = [(x+u*c-v*s, y+u*s+v*c, z+bottom+h)
                       for h in (0, height) for u,v in
                       ((dx-length/2,dy-width/2),(dx+length/2,dy-width/2),
                        (dx+length/2,dy+width/2),(dx-length/2,dy+width/2))]
            screen = [point(*v) for v in corners]
            if name:
                self.bounds[name] = self.bounds.get(name, QRectF()).united(QPolygonF(screen).boundingRect())
            for idx, tone in [((0,1,5,4),120), ((1,2,6,5),145),
                              ((2,3,7,6),130), ((3,0,4,7),105), ((4,5,6,7),90)]:
                a, b, d, _ = [screen[i] for i in idx]
                if (b.x()-a.x())*(d.y()-a.y()) >= (b.y()-a.y())*(d.x()-a.x()):
                    continue
                depth = sum((corners[i][0]*sa-corners[i][1]*ca)*cb + corners[i][2]*sb for i in idx)
                faces.append((depth, QPolygonF([screen[i] for i in idx]), QColor(color).darker(tone)))
        scene, t = self.model.scene, self.model.t
        name,z,c,s=None,0,1,0
        for x,y,kind in scene.get('racks',[]):
            lower=2.06 if kind=='Bridge' else 0
            box(0,0,lower,3.66,1.52,5.64-lower,'#517990')
        for x,y,length,levels in self.model.blocks:
            box(0,0,0,length,1.,levels*1.15,'#b3a68e')
        things = [(None, load_pose(keys, t)) for keys in self.model.goods.values()]
        for group in ('tracks', 'people'):
            things.extend((name, pose_at(frames,t)) for name,frames in scene.get(group, {}).items())
        p.setPen(Qt.PenStyle.NoPen)
        for name, pose in things:
            if pose is None:
                continue
            x,y,z,angle = pose
            if name:
                angle, lift, z = z, angle, 0
            c, s = cos(radians(angle)), sin(radians(angle))
            base = point(x,y)
            if not QRectF(self.rect()).adjusted(-4*scale,-4*scale,4*scale,4*scale).contains(base.toPoint()):
                continue
            p.setBrush(QColor(17,46,58,45))
            p.drawEllipse(point(x+.2,y-.15), scale*(1 if name else .7), scale*.45)
            if not name:
                box(0,0,0,1,.96,.86,'#cf762c')
                box(0,0,.86,.12,.96,.01,'#f8c787')
                continue
            if name in scene['tracks']:
                box(-.15,0,.18,2.1,1.16,.82,'#ffb51e')
                box(-.25,0,1.,1.18,1.,1.05,'#32657a')
                box(-.09,0,2.0175,1.48,1.04,.045,'#ffd152')
                for ax,ay,az in scene.get('anchors_m',()):
                    box(ax,ay,az-.0375,.1,.1,.075,'#00cfe2')
                for side in (-1,1):
                    box(.95,.38*side,.12,.16,.12,2.3,'#233e48')
                    box(1.56,.28*side,.1+lift,1.24,.1,.09,'#203640')
                    for wheel in (-.76,.56):
                        box(wheel,.55*side,0,.45,.16,.45,'#132e39')
                color = '#066680'
            else:
                for side in (-1,1):
                    box(0,.12*side,0,.18,.16,.84,'#233454')
                box(0,0,.8,.35,.49,.67,'#9047b6')
                box(0,0,1.47,.3,.3,.27,'#be8960')
                box(.04,0,1.72,.41,.38,.14,'#ffce37')
                color = '#713092'
            self.hits[name] = point(x,y,1)
            labels.append((name,point(x,y,2.5),color))
        for _, poly, color in sorted(faces, key=lambda f:f[0]):
            p.setBrush(color)
            p.setPen(QPen(color.darker(120),.45))
            p.drawPolygon(poly)
        for name, pos, color in labels:
            width=32 if len(name)>2 else 24
            rect = QRectF(pos.x()-width/2,pos.y()-18,width,17)
            if scene.get('site')=='A05':
                while any(rect.intersects(other) for other in self.tags.values()):
                    rect.translate(0,-18)
                p.setPen(QPen(QColor(color),1))
                p.drawLine(pos,rect.center())
            self.tags[name] = rect
            p.fillRect(rect, QColor('#d05420' if self.follow==name else color))
            p.setPen(QColor('white'))
            p.drawText(rect,Qt.AlignmentFlag.AlignCenter,name)
        p.end()
