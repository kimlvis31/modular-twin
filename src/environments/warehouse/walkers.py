"""Deterministic waypoint workers and pedestrian-first time reservations in CROSSStacks."""
from collections import defaultdict
from copy import copy
import math

from environments.warehouse.hour import HOUR, RAISE, conflict, envelope, pose_at
from environments.warehouse.routes import center

# Stations are in unused bays. The southern and northern cross aisles remain traversable.
HOMES = {'P1':(19.25,9.35), 'P2':(39.05,9.35), 'P3':(65.45,9.35), 'P4':(91.85,9.35),
         'P5':(25.85,58.85),'P6':(72.05,58.85),'P7':(6.05,43.45),'P8':(91.85,43.45)}
RADIUS = .55
CHECK = 12


def bounds(a,b):
    x,y=a[:2]
    u,v=b[:2]
    return min(x,u)-RADIUS,min(y,v)-RADIUS,max(x,u)+RADIUS,max(y,v)+RADIUS


def walk(home,points):
    """Axis-aligned walking at up to 1 m/s with separate pivots. Return facing east."""
    frames=[[0,*home,0,0]]
    def face(angle):
        t,x,y,yaw,_=frames[-1]
        turn=(angle-yaw+180)%360-180
        if turn:
            frames.append([t+abs(turn)//90,x,y,yaw+turn,0])
    for x,y in points:
        _,u,v,*_=frames[-1]
        if (x,y)==(u,v):
            continue
        if x!=u and y!=v:
            raise ValueError('Diagonal worker route')
        face(round(math.degrees(math.atan2(y-v,x-u))))
        t,_,_,yaw,_=frames[-1]
        frames.append([t+math.ceil(math.hypot(y-v,x-u)-1e-9),x,y,yaw,0])
    at=frames[-1][0]
    frames.append([at+CHECK,*frames[-1][1:]])
    for x,y in list(reversed(points[:-1]))+[home]:
        _,u,v,*_=frames[-1]
        if (x,y)==(u,v):
            continue
        face(round(math.degrees(math.atan2(y-v,x-u))))
        t,_,_,yaw,_=frames[-1]
        frames.append([t+math.ceil(math.hypot(y-v,x-u)-1e-9),x,y,yaw,0])
    face(0)
    return frames,at


class WorkShift:
    def __init__(self,orders,docks):
        self.tracks={name:[[0,*p,0,0]] for name,p in HOMES.items()}
        self.slots=defaultdict(list)
        self.jobs={}
        self.walks=[]
        self.yields=[]
        for t,i,leg,k,d in orders:
            x,_=center(docks[d-1])
            if leg=='in':
                team,cross,end=('P1','P2','P3','P4'),6.5,2.2
            else:
                team,cross,end=('P5','P6'),61.7,66.
            # Approach the side of the dock to prepare paperwork, not the pallet centre.
            side=x+1.4 if x<94 else x-1.4
            candidates=[self.plan(w,t,[(HOMES[w][0],cross),(side,cross),(side,end)]) for w in team]
            self.jobs[i]=self.book(min(candidates),t,i,leg)
        # Two patrols from opposite ends of the central cross aisle.
        for t in range(25,HOUR,240):
            for name,x,offset in [('P7',58.85,0),('P8',39.05,55)]:
                ready=t+offset
                plan=self.plan(name,ready,[(HOMES[name][0],33.55),(x,33.55),(x,39.05)])
                self.book(plan,ready,None,'patrol')

    def plan(self,name,ready,points):
        frames,at=walk(HOMES[name],points)
        start=max(ready,self.tracks[name][-1][0])
        boxes=[bounds(pose_at(frames,t),pose_at(frames,t+1)) for t in range(frames[-1][0])]
        # The previous worker keeps the aisle. Wait in the protected home bay.
        while any(conflict(b,other) for j,b in enumerate(boxes)
                  for _,other in self.slots.get(start+j,())):
            start+=1
        return start+at,start,name,frames,boxes

    def book(self,plan,ready,idx,role):
        at,start,name,frames,boxes=plan
        track=self.tracks[name]
        old=track[-1]
        if start>old[0]:
            track.append([start,*old[1:]])
        track.extend([start+t,x,y,yaw+old[3],z] for t,x,y,yaw,z in frames[1:])
        for j,b in enumerate(boxes):
            self.slots[start+j].append((name,b))
        row=dict(worker=name,role=role,source_index=idx,request_s=ready,depart_s=start,
                 arrive_s=at,done_s=at+CHECK,home_s=track[-1][0])
        self.walks.append(row)
        return row


def hold(trip,t,delay):
    """Extend a standstill between motions. Never cut into a lift, approach or transfer."""
    shifted=copy(trip)
    x,y,a,h=pose_at(trip.frames,t)
    stop=envelope((x,y,a,h),(x,y,a,h))
    shifted.frames=([f for f in trip.frames if f[0]<=t]+[[t+delay,x,y,a,h]]+
                    [[f[0]+delay,*f[1:]] for f in trip.frames if f[0]>t])
    shifted.boxes=trip.boxes[:t]+[stop]*delay+trip.boxes[t:]
    for field in ('present','pick','clear','drop','leave'):
        value=getattr(trip,field)
        if value>t:
            setattr(shifted,field,value+delay)
    return shifted


def reserve(original,earliest,bookings,shift):
    """Hold before crossing a pedestrian route. On incompatible reservations retry from home."""
    start=earliest
    rejected=[]
    def pedestrian(box,t):
        return next((w for w,b in shift.slots.get(t,()) if conflict(box,b)),None)
    def occupied(box,t):
        return any(conflict(box,b) for b in bookings.get(t,()))
    while True:
        trip=original
        waits=[]
        j=0
        while j<len(trip.boxes):
            area=trip.boxes[j]
            if occupied(area,start+j):
                break
            person=pedestrian(area,start+j)
            if not person:
                j+=1
                continue
            # Work backwards to the last stationary key outside a transfer.
            stopping=[t for t,x,y,yaw,h in trip.frames if t and t<=j and int(t)==t
                      and (t<trip.present or trip.clear<t<trip.drop-5 or trip.leave<t)
                      and h in (0,RAISE) and (not waits or start+t>waits[-1]['end_s'])]
            found=False
            for stop in reversed(stopping):
                stop=int(stop)
                pose=pose_at(trip.frames,stop)
                static=envelope(pose,pose)
                for delay in range(1,46):
                    when=start+stop+delay-1
                    if pedestrian(static,when) or occupied(static,when):
                        break
                    if any(pedestrian(trip.boxes[k],start+k+delay)
                           for k in range(stop,min(j+5,len(trip.boxes)))):
                        continue
                    trip=hold(trip,stop,delay)
                    waits.append(dict(worker=person,kind='aisle',begin_s=start+stop,
                                      end_s=start+stop+delay,conflict_s=start+j))
                    j=stop+delay
                    found=True
                    break
                if found:
                    break
            if not found:
                rejected.append(dict(worker=person,kind='dispatch',begin_s=start,end_s=start+1,
                                     conflict_s=start+j))
                break
        else:
            trip.waits=rejected+waits
            return start,trip
        start+=1
        if start>earliest+86400:
            raise RuntimeError('No feasible shift in the planning horizon')
