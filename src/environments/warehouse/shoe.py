"""First footwear order hour. Release picking waves, then advance workers in one-second ticks."""
import csv
import math
import re
from collections import defaultdict, deque
from datetime import datetime
from .sources import DEFAULT_DATA, PROJECT, fingerprint

LIB=PROJECT/'assets/warehouse'
LANES=(41.41679,42.9677,45.926,48.923,51.92,54.918,57.915,60.912,63.909,66.907,69.8653)


def read(path,sep=';'):
    with path.open(encoding='utf-8-sig',newline='') as f:
        rows=csv.reader(f,delimiter=sep)
        next(rows)
        for i,row in enumerate(rows):
            yield i,[v.strip() for v in row]


def get_waves(folder):
    orders=folder/'Customer_Order.csv'
    picks=folder/'Picking_Wave.csv'
    loc=folder/'Storage_Location.csv'
    table=LIB/'tables/A05_locations.csv'
    raw={r[0]:list(map(int,r[2:])) for i,r in read(loc,',')}
    with table.open(encoding='utf-8-sig') as f:
        mapping={v['originalLocation']:v for v in csv.DictReader(f)}
    stamps={}
    for i,r in read(orders):
        w=r[7]
        stamp=datetime.strptime(r[6],'%d/%m/%Y %H:%M')
        stamps[w]=max(stamps.get(w,stamp),stamp)
    origin=min(stamps.values())
    waves={w:dict(wave=w,requested_s=int((d-origin).total_seconds()),lines=[],missing=[])
           for w,d in stamps.items() if (d-origin).total_seconds()<3600}
    for i,(w,ref,size,qty,code,who) in read(picks):
        if w not in waves:
            continue
        rec=waves[w]
        actor='P'+str(int(who.split('_')[-1]))
        if rec.setdefault('worker',actor)!=actor:
            raise ValueError('Multiple workers in a wave')
        line=dict(source_index=i,wave=w,worker=actor,location=code,qty=int(qty))
        if code not in mapping:
            rec['missing'].append(line)
            continue
        p=mapping[code]
        if raw[code]!=[int(p['source_'+k]) for k in ('x','y','level')] or int(p['source_level'])>2:
            raise ValueError('Footwear stop needs an updated rack mapping')
        line.update(x_m=float(p['stop_x_m']),y_m=float(p['stop_y_m']),level=int(p['source_level']))
        rec['lines'].append(line)
    return origin,sorted(waves.values(),key=lambda v:(v['requested_s'],v['wave'])),[orders,picks,loc,table]


def route(home,lines):
    """One-way S route. Visit both faces of each aisle, with no passing on the circuit."""
    points=[]
    def add(x,y,line=None):
        points.append((x,y,line))
    add(55.,home[1])
    grouped=defaultdict(list)
    for p in lines:
        lane=min(range(len(LANES)),key=lambda j:abs(LANES[j]-p['y_m']))
        if abs(LANES[lane]-p['y_m'])>.05:
            raise ValueError('Unsupported aisle')
        grouped[lane].append(p)
    for j,y in enumerate(LANES):
        left,right=3.7,53.4
        add(55. if not j else left if j%2 else right,y)
        for line in sorted(grouped[j],key=lambda p:p['x_m'],reverse=not j%2):
            add(line['x_m'],line['y_m'],line)
        add(right if j%2 else left,y)
    add(3.7,72.)
    add(55.,72.)
    add(55.,home[1])
    add(*home)
    return deque(points)


def near(a,b):
    return not (a[2]+.96<=b[0] or b[2]+.96<=a[0] or a[3]+.96<=b[1] or b[3]+.96<=a[1])


class Picker:
    def __init__(self,name,i):
        self.name=name
        self.home=(58.,46.+i*2.5)
        self.track=[[0,*self.home,180,0]]
        self.jobs=deque()
        self.path=deque()
        self.wait=0
        self.hold=0

    def bounds(self):
        x,y=self.track[-1][1:3]
        return (x,y,x,y)

    def tick(self,t,others):
        if not self.path:
            if not self.jobs or self.jobs[0]['requested_s']>t:
                return self.bounds()
            self.job=self.jobs.popleft()
            self.job['start_s']=t
            self.path=route(self.home,self.job['lines'])
            self.hold=0
        if self.wait:
            self.wait-=1
            return self.bounds()
        x,y,a,_=self.track[-1][1:]
        u,v,line=self.path[0]
        d=math.hypot(u-x,v-y)
        if d>1+1e-8:
            u,v=x+(u-x)/d,y+(v-y)/d
        box=min(x,u),min(y,v),max(x,u),max(y,v)
        if any(near(box,b) for b in others):
            self.hold+=1
            return self.bounds()
        angle=math.degrees(math.atan2(v-y,u-x)) if d else a
        angle=a+(angle-a+180)%360-180
        if self.track[-1][0]<t:
            self.track.append([t,*self.track[-1][1:]])
        self.track.append([t+1,u,v,round(angle,5),0])
        if d<=1+1e-8:
            self.path.popleft()
            if line:
                self.wait=3+line['qty']
                line.update(arrive_s=t+1,done_s=t+1+self.wait)
            if not self.path:
                self.job.update(returned_s=t+1,wait_s=self.hold)
        return box


def simplify(track):
    result=[]
    for c in track:
        if len(result)>=2:
            a,b=result[-2:]
            if all(abs((b[i]-a[i])*(c[0]-b[0])-(c[i]-b[i])*(b[0]-a[0]))<1e-7 for i in (1,2,3)):
                result.pop()
        result.append(c)
    return result


def racks():
    text=(LIB/'A05.usda').read_text(encoding='utf8')
    for kind,x,y in re.findall(r'def Xform "Bay_[^"]+" \(\s*prepend references = @\./library/(Rack|Bridge).usda@[^}]+?translate = \(([^,]+), ([^,]+),',text):
        yield [float(x),float(y),kind]


def build_shoe(root=DEFAULT_DATA):
    origin,waves,files=get_waves(root/'A05_Footwear_WMS')
    staff={name:Picker(name,i) for i,name in enumerate(sorted({w['worker'] for w in waves}))}
    for w in waves:
        staff[w['worker']].jobs.append(w)
    t=0
    while any(a.jobs or a.path for a in staff.values()):
        if t>=36000:
            raise RuntimeError('Footwear circulation stalled')
        occupied={k:p.bounds() for k,p in staff.items()}
        for name,p in staff.items():
            occupied[name]=p.tick(t,[b for k,b in occupied.items() if k!=name])
        t+=1
    jobs=[]
    for i,w in enumerate(waves):
        lines=sorted(w['lines'],key=lambda l:l['arrive_s'])
        first,last=lines[0],lines[-1]
        jobs.append(dict(source_index=i,leg='pick',wave=w['wave'],truck=w['worker'],
                         requested_s=w['requested_s'],start_s=w['start_s'],picked_s=first['arrive_s'],
                         dropped_s=last['done_s'],returned_s=w['returned_s'],wait_s=w['wait_s'],
                         from_m=[first['x_m'],first['y_m']],to_m=[last['x_m'],last['y_m']],
                         mapped=len(lines),missing=len(w['missing']),qty=sum(l['qty'] for l in lines)))
    return dict(site='A05',origin=origin.isoformat(),width=72.,height=82.,racks=list(racks()),
                duration_s=max(3600,t),tracks={},people={k:simplify(p.track) for k,p in staff.items()},
                events=jobs,picks=[l for w in waves for l in w['lines']],
                missing=[l for w in waves for l in w['missing']],
                input_sha256={p.name:fingerprint(p) for p in files})
