"""WEPAStacks first demand hour. One truck and one crossing per service aisle."""
import csv
from collections import Counter, defaultdict, deque

from .hour import HOUR, Journey, Station
from .sources import DEFAULT_DATA, PROJECT, cells, fingerprint, layout, read_json

AISLES = (14,35,56)
TABLE = PROJECT/'assets/warehouse/tables/A02_inventory.csv'


def point(row,col):
    return [round((col+.5)*1.4,2),round((73.5-row)*1.4,2)]


def assign_stock(grid, initial):
    """Keep initial load identities, clearing two approach rows and the west spine."""
    with TABLE.open(encoding='utf-8-sig') as f:
        units=list(csv.DictReader(f))
    if Counter(v['sku'] for v in units)!=Counter(initial):
        raise ValueError('Paper inventory does not match the dataset')
    allowed={(r,c) for r,c in cells(grid,0) if c>=5 and min(abs(r-i) for i in AISLES)>2
             and not (c==6 and min(abs(r-i) for i in AISLES)<=4)
             and not (11<=c<=60 and min(abs(r-i) for i in AISLES)==3)}
    stacks=defaultdict(list)
    moved=[]
    for u in units:
        pos=int(u['row']),int(u['col'])
        if pos in allowed:
            stacks[pos].append(u)
        else:
            moved.append(u)
    empty=sorted(allowed-set(stacks),key=lambda p:(-min(abs(p[0]-i) for i in AISLES),p))
    if 3*len(empty)<len(moved):
        raise ValueError('Initial stock exceeds protected layout')
    for i,u in enumerate(moved):
        stacks[empty[i//3]].append(u)
    stock=[[r,c,len(items)] for (r,c),items in stacks.items()]
    manifest=[(u['load_id'],int(u['sku']),r,c,z) for (r,c),items in stacks.items()
              for z,u in enumerate(items,1)]
    return stock,manifest


class PaperTrip(Journey):
    def __init__(self,aisle,door,slot,yaw):
        y=point(aisle,0)[1]
        self.frames=[[0,4.,y,yaw,0]]
        if door==1:
            # The corner has insufficient sweep for a truck. A transfer link feeds the spine.
            src=Station(4.,point(4,0)[1],4.,point(7,0)[1],90)
            self.move(src.u,src.v)
        else:
            src=Station(.7,y,4.,y,180)
        self.source=[src.x,src.y]
        self.present,self.pick,_,_=self.transfer(src,True)
        if door==1:
            self.move(4.,y,reverse=True)
        x,v=point(*slot)
        self.move(5.6,y)
        first=self.time
        self.move(12.6,y)
        self.move(x,y)
        _,_,self.drop,self.leave=self.transfer(Station(x,v,x,y,90 if v>y else -90),False)
        self.move(12.6,y)
        second=self.time
        self.move(5.6,y)
        self.move(4.,y)
        self.gates={first:1,second:-1}


def build_paper(root=DEFAULT_DATA):
    folder=root/'A02_WEPAStacks'
    files=[folder/n for n in ('1_layout.csv','2_orders.json','3_initial_fill_lvl.json')]
    grid=layout(files[0])
    raw=read_json(files[1])
    origin=raw[0][2]
    initial=read_json(files[2])
    stock,manifest=assign_stock(grid,initial)
    parked={(r,c) for r,c,n in stock}
    queues=defaultdict(deque)
    for i,row in enumerate(raw):
        op,sku,t,d,batch,week=row
        if origin<=t<origin+HOUR:
            if op!='delivery' or d not in range(1,5):
                raise ValueError('Unexpected WEPA first-hour order')
            queues[AISLES[max(0,d-2)]].append((t-origin,i,sku,d,batch,week))
    events,tracks,people,holds={},{},{},[]
    for k,r in enumerate(AISLES,1):
        y=point(r,0)[1]
        name,who=f'F{k}',f'P{k}'
        truck=tracks[name]=[[0,4.,y,180,0]]
        worker=people[who]=[[0,9.1,y-4.2,90,0]]
        free=deque((i,j) for j in range(11,61) for i in (r-3,r+3)
                   if grid[i][j]==0 and (i,j) not in parked)
        q=queues[r]
        trip=None
        # A worker already crossing keeps priority. A truck already in the crossing clears it first.
        next_walk=17+11*k
        side=1
        t=0
        while q or trip or t<HOUR or worker[-1][0]>t:
            if t>86400:
                raise RuntimeError('Paper crossing failed to clear')
            if not trip and q and q[0][0]<=t:
                req,idx,sku,door,batch,week=q.popleft()
                if not free:
                    raise ValueError('No accessible receiving slot')
                slot=free.popleft()
                trip=PaperTrip(r,door,slot,truck[-1][3])
                j=delay=0
                start=t
                if t>truck[-1][0]:
                    truck.append([t,*truck[-1][1:]])
                index=1
                inside=False
                time_map={}
            if next_walk<=t and next_walk<HOUR and not (trip and inside):
                if worker[-1][0]<t:
                    worker.append([t,*worker[-1][1:]])
                a=worker[-1][3]
                worker.extend([[t+9,9.1,y+side*4.2,a,0],[t+11,9.1,y+side*4.2,a+180,0]])
                side=-side
                next_walk=t+53+4*k
            if trip:
                if j in trip.gates and worker[-1][0]>t:
                    if not holds or holds[-1]['end_s']!=t or holds[-1]['truck']!=name:
                        holds.append(dict(truck=name,worker=who,source_index=idx,begin_s=t,end_s=t))
                    holds[-1]['end_s']=t+1
                    delay+=1
                    t+=1
                    continue
                if j in trip.gates:
                    inside=True
                    if truck[-1][0]<t:
                        truck.append([t,*truck[-1][1:]])
                time_map[j]=t
                j+=1
                while index<len(trip.frames) and trip.frames[index][0]<=j:
                    local,*pose=trip.frames[index]
                    truck.append([start+local+delay,*pose])
                    index+=1
                if inside and (truck[-1][1]>=12.6 or truck[-1][1]<=5.6):
                    inside=False
                if j==trip.time:
                    events[idx]=dict(source_index=idx,cargo=idx+1,sku=sku,batch=batch,week=week,
                        leg='in',dock=door,truck=name,requested_s=req,start_s=start,
                        present_s=time_map[trip.present],picked_s=time_map[trip.pick],
                        dropped_s=time_map[trip.drop],cleared_s=time_map[trip.leave],returned_s=t+1,
                        row=slot[0],col=slot[1],from_m=trip.source,to_m=point(*slot),
                        feeder=door==1,wait_s=delay)
                    trip=None
            t+=1
    return dict(site='A02',grid=grid,stock=stock,initial_units=manifest,origin_s=origin,
                width=175.,height=103.6,tracks=tracks,people=people,events=[events[i] for i in sorted(events)],
                yields=holds,duration_s=max(HOUR,max(f[-1][0] for f in [*tracks.values(),*people.values()])),
                input_sha256={p.name:fingerprint(p) for p in files+[TABLE]})
