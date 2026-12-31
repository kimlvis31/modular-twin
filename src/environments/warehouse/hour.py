"""Dataset-only A03 playback. The clock is relative to the first order, in seconds."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
import math

from environments.warehouse.sources import DEFAULT_DATA, cross, fingerprint
from environments.warehouse.routes import center

HOUR = 3600
OFFSET = 1.69                     # carriage to pallet centre
DEAD = .019                       # tine top to underside of the pallet deck
RAISE = .259                      # loaded pallet base at 0.24 m
ROADS = (3.85, 33.55, 64.35)
VEHICLES = ('F1', 'F2', 'F3', 'F4')
HOME_COLS = (26, 38, 62, 74)
SPEED = (1.85, 1.45)             # synthetic empty / loaded, m/s
CLEARANCE = .12


@dataclass(frozen=True)
class Station:
    """The centre of the pallet and the point where the truck turns to face it."""
    x: float
    y: float
    u: float
    v: float
    heading: int


def dock(cell):
    x, y = center(cell)
    south = cell[0] == 61
    return Station(x, y, x, ROADS[0 if south else 2], -90 if south else 90)


def bay(cell):
    r, c = cell
    x, y = center(cell)
    return Station(x, y, center((r, c-3))[0], y, 0)


def home(i):
    # One dedicated empty bay to the right of each through lane.
    return bay((54, HOME_COLS[i] + 3))


def unit(yaw):
    a = math.radians(yaw)
    return round(math.cos(a), 10), round(math.sin(a), 10)


def pose_at(frames, t):
    i = bisect_right(frames, t, key=lambda f: f[0])
    if not i or i == len(frames):
        return frames[0 if not i else -1][1:]
    a, b = frames[i-1:i+1]
    s = (t-a[0])/(b[0]-a[0])
    return [v+(w-v)*s for v,w in zip(a[1:], b[1:])]


def envelope(a, b):
    """Bounds over one translation or turn, including counterweight and loaded fork tips."""
    x, y, heading, _ = a
    if heading != b[2]:
        return (x-2.34, y-2.34, x+2.34, y+2.34)
    u, v = unit(heading)
    dx, dy = abs(v)*.575, abs(u)*.575
    return (min(x,b[0])+min(-1.17*u,2.24*u)-dx, min(y,b[1])+min(-1.17*v,2.24*v)-dy,
            max(x,b[0])+max(-1.17*u,2.24*u)+dx, max(y,b[1])+max(-1.17*v,2.24*v)+dy)


def conflict(a, b):
    return not (a[2]+CLEARANCE <= b[0] or b[2]+CLEARANCE <= a[0] or
                a[3]+CLEARANCE <= b[1] or b[3]+CLEARANCE <= a[1])


class Journey:
    """Sparse kinematic keyframes. Each segment changes only one axis, yaw or lift."""
    def __init__(self, base, src, dst, lane):
        self.frames = [[0, base.x, base.y, 180, 0]]
        self.move(base.u,base.v)
        self.travel(src.u,src.v, lane)
        self.present, self.pick, _, self.clear = self.transfer(src, True)
        self.travel(dst.u,dst.v, lane)
        _, _, self.drop, self.leave = self.transfer(dst, False)
        self.travel(base.u,base.v, lane)
        self.turn(180)
        self.move(base.x,base.y, reverse=True)
        self.boxes = [envelope(pose_at(self.frames,t),pose_at(self.frames,t+1))
                      for t in range(self.time)]

    @property
    def time(self):
        return self.frames[-1][0]

    def change(self, seconds, **kw):
        t, *old = self.frames[-1]
        new = [kw.get(k,v) for k,v in zip(('x','y','yaw','lift'),old)]
        # Linear middle with half-second acceleration ramps. Integer endpoints
        # allow a conservative one-second reservation for each swept rectangle.
        for j in sorted({.25,.5,seconds-.5,seconds-.25,seconds}):
            if j<=0:
                continue
            f = (j*j if j<=.5 else seconds-.5-(seconds-j)**2 if j>=seconds-.5 else j-.25)
            f /= seconds-.5
            self.frames.append([t+j,*[round(a+(b-a)*f,7) for a,b in zip(old,new)]])

    def turn(self, direction):
        yaw = self.frames[-1][3]
        diff = (direction-yaw+180)%360-180
        if diff:
            self.change(int(abs(diff)/90*2),yaw=yaw+diff)

    def move(self,x,y,reverse=False,slow=False):
        _,u,v,_,lift = self.frames[-1]
        if abs(x-u)<1e-6 and abs(y-v)<1e-6:
            return
        if min(abs(x-u),abs(y-v))>1e-6:
            raise ValueError('Aisle leg is not axis-aligned')
        angle = round(math.degrees(math.atan2(y-v,x-u)))
        self.turn(angle+180 if reverse else angle)
        velocity = .78 if slow else SPEED[int(lift>0)]
        self.change(math.ceil(math.hypot(x-u,y-v)/velocity+.5),x=x,y=y)

    def travel(self,x,y,lane):
        _,u,v,*_ = self.frames[-1]
        if abs(x-u)<1e-6:
            # Dock columns need not themselves be through lanes.
            if any(abs(u-center((31,c))[0])<1e-6 for c in range(2,87,6)) or y==v:
                self.move(x,y)
                return
        if v in ROADS and y in ROADS and y!=v:
            self.move(lane,v)
            self.move(lane,y)
        else:
            cross_y = min(ROADS,key=lambda q: abs(v-q)+abs(y-q))
            if v in ROADS:
                cross_y=v
            if y in ROADS:
                cross_y=y
            self.move(u,cross_y)
            self.move(x,cross_y)
        self.move(x,y)

    def transfer(self, station, picking):
        self.turn(station.heading)
        begin = self.time
        u,v = unit(station.heading)
        self.move(station.x-u*OFFSET, station.y-v*OFFSET, slow=True)
        if picking:
            self.change(1,lift=DEAD)
            pickup = self.time
            self.change(2,lift=RAISE)
            drop = None
        else:
            self.change(2,lift=DEAD)
            drop = self.time
            self.change(1,lift=0)
            pickup = None
        self.move(station.u,station.v,reverse=True,slow=True)
        return begin,pickup,drop,self.time


def build_hour(root=DEFAULT_DATA, *, storage='COL', traffic='none'):
    """Run the original replay or the pedestrian comparison on the same 66 requests."""
    if storage not in ('COL','CTD') or traffic not in ('none','prep','priority'):
        raise ValueError('Unknown storage or traffic policy')
    grid,docks,inbound,outbound,hashes = cross(root)
    initial=root/'A03_CROSSStacks'/'3_initial_fill_lvl.json'
    hashes[initial.name]=fingerprint(initial)
    orders = sorted((t,idx,leg,k,d) for leg,book in [('in',inbound),('out',outbound)]
                    for k,(t,d,idx) in book.items() if 0<=t<HOUR)
    if storage=='CTD':
        import json
        rows=json.loads((initial.parent/'2_orders.json').read_text(encoding='utf-8-sig'))
        destinations={i:rows[i][4] for _,i,leg,_,_ in orders if leg=='in'}
    if traffic!='none':
        from environments.warehouse.walkers import WorkShift, reserve
        shift=WorkShift(orders,docks)
    # The middle cell in each triple is reachable from the lane on the west.
    # Keep the approach cell empty, and separate storage from parking and turns.
    pool={(r,c) for r in (34,38,42,46,50) for c in range(5,86,6)
          if grid[r][c]==grid[r][c-1]==0 and grid[r][c-3]==-5}
    parking=[home(i) for i in range(len(VEHICLES))]
    tracks={name:[[0,p.x,p.y,180,0]] for name,p in zip(VEHICLES,parking)}
    bookings=defaultdict(list)
    available=defaultdict(int)
    release,slots,events={},{},[]
    for requested,idx,leg,cargo,d in orders:
        terminal=dock(docks[d-1])
        if leg=='in':
            target=terminal if storage=='COL' else dock(docks[destinations[idx]-1])
            slot=min(pool,key=lambda c:(abs(bay(c).u-target.x)+abs(bay(c).y-target.v),c))
            pool.remove(slot)
            slots[cargo]=slot
            src,dst=terminal,bay(slot)
            ready=requested
        else:
            slot=slots[cargo]
            src,dst=bay(slot),terminal
            ready=max(requested,release[cargo])
        if traffic!='none':
            ready=max(ready,shift.jobs[idx]['done_s'])
        options=[]
        for i,truck in enumerate(VEHICLES):
            trip=Journey(parking[i],src,dst,bay(slot).u)
            start=max(ready,tracks[truck][-1][0],available[d])
            if traffic=='priority':
                start,trip=reserve(trip,start,bookings,shift)
            else:
                while any(conflict(area,prev) for j,area in enumerate(trip.boxes)
                          for prev in bookings.get(start+j,())):
                    start+=1
            options.append((start+trip.drop,start,truck,trip))
        _,start,truck,trip=min(options)
        for j,area in enumerate(trip.boxes):
            bookings[start+j].append(area)
        frames=tracks[truck]
        # Carry an unwrapped yaw across jobs. A parked truck never spins while idle.
        adjust=frames[-1][3]-180
        if frames[-1][0]<start:
            frames.append([start,*frames[-1][1:]])
        frames.extend([start+t,x,y,yaw+adjust,h] for t,x,y,yaw,h in trip.frames[1:])
        available[d]=start+(trip.clear if leg=='in' else trip.leave)
        if leg=='in':
            release[cargo]=start+trip.leave
        events.append(dict(source_index=idx,cargo=cargo,leg=leg,dock=d,requested_s=requested,
                           ready_s=ready,truck=truck,start_s=start,present_s=start+trip.present,
                           picked_s=start+trip.pick,dropped_s=start+trip.drop,
                           cleared_s=start+trip.leave,returned_s=start+trip.time,
                           row=slot[0],col=slot[1],from_m=[src.x,src.y],to_m=[dst.x,dst.y]))
        if traffic!='none':
            events[-1].update(worker=shift.jobs[idx]['worker'],prepared_s=shift.jobs[idx]['done_s'])
        if traffic=='priority':
            shift.yields.extend(dict(source_index=idx,truck=truck,**wait) for wait in trip.waits)
    scene=dict(format='mt.a03.hour.v1',grid=grid,tracks=tracks,events=events,
               input_sha256=hashes,duration_s=max(HOUR,max(t[-1][0] for t in tracks.values())))
    if storage!='COL' or traffic!='none':
        scene.update(storage=storage,traffic=traffic)
    if traffic!='none':
        scene['checks']=list(shift.jobs.values())
    if traffic=='priority':
        scene.update(people=shift.tracks,walks=shift.walks,yields=shift.yields)
        scene['duration_s']=max(scene['duration_s'],max(f[-1][0] for f in shift.tracks.values()))
    return scene


def status(event,t):
    if t<event['requested_s']: return 'future'
    if t<event['start_s']: return 'waiting'
    if t<event['picked_s']: return 'approach'
    if t<event['dropped_s']: return 'carrying'
    return 'done'


def inventory(events,t):
    result={}
    for e in events:
        if t<e['requested_s']: continue
        k=e['cargo']
        if t>=e['dropped_s']:
            result[k]='stored' if e['leg']=='in' else 'shipped'
        elif t>=e['picked_s']:
            result[k]=e['truck']
        elif e['leg']=='in':
            result[k]='dock' if t>=e['present_s'] else 'queued'
    return result


def summary(scene,t):
    jobs=[e for e in scene['events'] if e['requested_s']<=t]
    done=[e for e in jobs if e['dropped_s']<=t]
    stock=list(inventory(jobs,t).values())
    return dict(time_s=t,requests=len(jobs),completed=len(done),pending=len(jobs)-len(done),
                waiting=sum(e['start_s']>t for e in jobs),
                inbound_done=sum(e['leg']=='in' for e in done),outbound_done=stock.count('shipped'),
                stored=stock.count('stored'),carried=sum(k in VEHICLES for k in stock),
                at_dock=stock.count('dock'),in_queue=stock.count('queued'))
