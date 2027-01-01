"""Display the known floor plan and only estimates available to the controller."""
from itertools import groupby
from math import cos, isfinite, pi, radians, sin

from PySide6.QtCore import Qt, QPointF, QRectF, QLineF
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QPushButton, QSplitter, QWidget


class ViewColumn(QSplitter):
    """A single column that disappears when both views are off."""
    def __init__(self, parent):
        super().__init__(Qt.Vertical)
        parent.addWidget(self)
        self.setChildrenCollapsible(False)
        self.setHandleWidth(7)

    def bind(self, controls, truth, perception, log, sensors, *, perceived=True):
        self.setSizes([360,320])
        def update():
            self.setVisible(any(controls.buttons[name].isChecked()
                                for name in ('Ground Truth','Perceived')))
        controls.bind(truth, perception, log, sensors, perceived=perceived)
        for name in ('Ground Truth','Perceived'):
            controls.buttons[name].toggled.connect(update)
        update()


class PanelControls(QHBoxLayout):
    def __init__(self, layout):
        super().__init__()
        layout.addLayout(self)
        self.setSpacing(7)
        self.buttons = {}
        for title in ('Ground Truth', 'Perceived', 'Log', 'Sensors'):
            button = QPushButton(title)
            button.setCheckable(True)
            self.addWidget(button)
            self.buttons[title] = button

    def bind(self, truth, perception, log, sensors, *, perceived=True):
        for button, panel, initial in zip(self.buttons.values(), (truth, perception, log, sensors),
                                          (True, perceived, True, False)):
            show = panel if callable(panel) else panel.setVisible
            button.toggled.connect(show)
            button.setChecked(initial)
            if not initial:
                show(False)


def map_fixes(decision, width, height):
    """Do not project a range-only baseline onto the warehouse X axis."""
    fixes = {}
    if decision.get('stale'):
        return fixes
    for state in decision.get('states', []):
        if not state.get('valid') or state.get('frame_id') not in ('map', 'world'):
            continue
        pos = state.get('p_m')
        if not isinstance(pos, (list, tuple)) or len(pos) < 2:
            continue
        x, y = pos[:2]
        if (all(type(v) in (int, float) and isfinite(v) for v in (x,y))
                and 0 <= x <= width and 0 <= y <= height):
            fixes[state['object_id']] = (x, y)
    return fixes


def grid_blocks(grid):
    """Merge matching horizontal runs on successive rows into plan rectangles."""
    active = {}
    for row, cells in enumerate((*grid, ())):
        runs = {}
        start = 0
        for kind, group in groupby(cells):
            end = start + sum(1 for _ in group)
            if kind in (-1, -3, -4, -5, 0):
                key = kind, start, end
                runs[key] = active.pop(key, row)
            start = end
        for (kind, left, right), top in active.items():
            yield kind, left, top, right, row
        active = runs


def plan_edges(width, height, grid, racks, screens):
    """Static plan geometry only. Ground cells are never extruded into inventory."""
    edges = [[], [], []]

    def outline(x, y, a, b, z, layer):
        plane = [(x,y,z), (a,y,z), (a,b,z), (x,b,z)]
        edges[layer].extend(zip(plane, plane[1:] + plane[:1]))
        return plane

    def box(x,y,a,b,base,top,layer):
        bottom = outline(x,y,a,b,base,layer)
        upper = outline(x,y,a,b,top,layer)
        edges[layer].extend(zip(bottom, upper))

    outline(0,0,width,height,0,2)
    for kind,l,t,r,b in grid_blocks(grid):
        dx, dy = width/len(grid[0]), height/len(grid)
        x, y, a, upper = l*dx, height-b*dy, r*dx, height-t*dy
        if kind == -1:
            box(x,y,a,upper,0,3,1)
        elif kind in (-3,-4):
            outline(x,y,a,upper,0,2)
        else:
            outline(x,y,a,upper,0,0 if kind == -5 else 1)
    for x,y,kind in racks:
        box(x-1.83,y-.76,x+1.83,y+.76,2.06 if kind=='Bridge' else 0,5.64,1)
    for x,y,z,a,b,c in screens:
        box(x,y,a,b,z,c,2)
    return edges


class PerceivedMap(QWidget):
    """Orthographic plan or orbit view. Accept only static geometry and estimates."""
    def __init__(self, width, height, *, grid=(), racks=(), screens=()):
        super().__init__()
        self.w, self.h = width, height
        self.edges = plan_edges(width,height,grid,racks,screens)
        self.setAccessibleName('Perceived')
        self.setMinimumSize(190, 150)
        self.mode = QComboBox(self)
        self.mode.addItems(['2D','3D'])
        self.mode.setAccessibleName('Perceived projection')
        self.mode.setStyleSheet('QComboBox {color:white;background:#222;border:1px solid #888;'
                                'padding:4px 9px;border-radius:4px;}'
                                'QAbstractItemView {background:#222;color:white;'
                                'selection-background-color:white;selection-color:black;}')
        self.mode.setFixedSize(74, 32)
        self.mode.move(10,10)
        self.mode.currentIndexChanged.connect(self.reset)
        self.reset()
        self.present(None)

    def reset(self):
        self.azimuth, self.elevation = -28., 49.
        self.pan = QPointF()
        self.zoom = 1.
        self.drag = None
        self.cache = None
        self.update()

    def present(self, decision, decisions=None):
        self.fixes = {}
        for item in decisions if decisions is not None else [decision or {}]:
            self.fixes.update(map_fixes(item, self.w, self.h))
        if decision is None:
            self.detail = 'No observations recorded'
        else:
            requests = decision.get('requests')
            if requests is None:
                self.detail = 'Control unavailable'
            elif requests:
                priority = max(r.get('priority', 0) for r in requests)
                self.detail = f'Ranging requested  ·  Priority {priority}'
            else:
                self.detail = 'No ranging request'
        self.update()

    def mousePressEvent(self, event):
        self.drag = event.position(), event.button()

    def mouseMoveEvent(self, event):
        if not self.drag:
            return
        old, button = self.drag
        delta = event.position()-old
        self.drag = event.position(), button
        if self.mode.currentIndex() and button == Qt.LeftButton:
            self.azimuth -= delta.x()*.45
            self.elevation = min(89., max(8., self.elevation+delta.y()*.35))
        else:
            self.pan += delta
        self.update()

    def mouseReleaseEvent(self, event):
        self.drag = None

    def mouseDoubleClickEvent(self, event):
        self.reset()

    def wheelEvent(self, event):
        self.zoom = max(.4, min(15., self.zoom*1.18**(event.angleDelta().y()/120)))
        self.update()

    def projection(self):
        orbit = self.mode.currentIndex()
        yaw, pitch = (radians(self.azimuth), radians(self.elevation)) if orbit else (0, pi/2)
        c,s,cp,sp = cos(yaw),sin(yaw),cos(pitch),sin(pitch)
        span = self.w*abs(c)+self.h*abs(s)
        depth = (self.h*abs(c)+self.w*abs(s))*sp + 6*cp
        scale = self.zoom*min((self.width()-24)/span,(self.height()-84)/depth)
        center = QPointF(self.width()/2, self.height()/2+7) + self.pan

        def point(x,y,z=0):
            u,v = x-self.w/2, y-self.h/2
            return center + QPointF(scale*(u*c+v*s), -scale*((v*c-u*s)*sp+(z-3)*cp))
        return point

    def paintEvent(self, event):
        w,h = self.width(),self.height()
        project = self.projection()
        key = (w,h,self.devicePixelRatioF(),self.mode.currentIndex(),self.azimuth,
               self.elevation,self.zoom,QPointF(self.pan))
        if self.cache != key:
            ratio = self.devicePixelRatioF()
            self.background = QPixmap(round(w*ratio), round(h*ratio))
            self.background.setDevicePixelRatio(ratio)
            self.background.fill(QColor('#101010'))
            with QPainter(self.background) as p:
                p.setClipRect(QRectF(0,44,w,h-77))
                p.setRenderHint(QPainter.Antialiasing)
                for lines, color in zip(self.edges, ('#454545','#bcbcbc','#ffffff')):
                    p.setPen(QPen(QColor(color), 1))
                    if lines:
                        p.drawLines([QLineF(project(*a),project(*b)) for a,b in lines])
            self.cache = key
        with QPainter(self) as p:
            p.drawPixmap(0,0,self.background)
            p.setRenderHint(QPainter.Antialiasing)
            p.save()
            p.setClipRect(QRectF(0,44,w,h-77))
            for name, (u,v) in self.fixes.items():
                pt = project(u,v)
                color = QColor('#ffac40' if name.lower().startswith('f') else '#38d9f2')
                p.setBrush(color)
                p.setPen(QPen(QColor('#101010'),1.5))
                if self.mode.currentIndex():
                    head = project(u,v,2.0)
                    p.setPen(QPen(color,3))
                    p.drawLine(pt,head)
                    pt = head
                p.drawEllipse(pt,6,6)
                span = p.fontMetrics().horizontalAdvance(name)+10
                box = QRectF(max(0,min(w-span,pt.x()-span/2)),max(44,pt.y()-30),span,20)
                p.fillRect(box,QColor('#171717'))
                p.setPen(color)
                p.drawText(box,Qt.AlignCenter,name)
            p.restore()
            status = f'{len(self.fixes)} located' if self.fixes else 'Unlocated'
            p.setPen(QColor('#e6e6e6'))
            p.drawText(QRectF(90,10,w-100,28), Qt.AlignRight|Qt.AlignVCenter, status)
            p.drawText(QRectF(6,h-31,w-12,24), Qt.AlignCenter,
                       p.fontMetrics().elidedText(self.detail,Qt.ElideRight,w-12))
