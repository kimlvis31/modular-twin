"""One-hour multi-site schedules with explicit, deterministic supplemental patrols."""
import json
import math

from environments.warehouse.hour import HOUR, build_hour, envelope, pose_at
from environments.warehouse.hour_export import carried_track, load_hour, make_usd
from environments.warehouse.sources import PROJECT, fingerprint

SITES = {"a2_base":"A02", "a3_base":"A03", "a5_base":"A05"}
ORIGINAL = {"A02":"a02_hour", "A03":"a03_people/COL", "A05":"a05_hour"}


# Front left, front right, rear right, rear left. Relative to the USD floor origin.
ROOF = ((.36,.45,2.10),(.36,-.45,2.10),(-.54,-.45,2.10),(-.54,.45,2.10))


def clip(frames):
    return [row for row in frames if row[0] < HOUR] + [[HOUR, *pose_at(frames, HOUR)]]


def patrol(a, b, index, vehicle=False):
    # Phase and dwell differ by actor. Vehicles reverse on the same service lane.
    heading = 90 if a[0] == b[0] else 0
    travel = math.ceil(math.dist(a,b) / (1.45 if vehicle else 1.1))
    dwell = 7 + index % 6 if vehicle else 39 + index * 7 % 23
    t = 1 + index * 17 % dwell
    frames = [[0,*a,heading,0]]
    while t < HOUR:
        frames.extend([[t,*a,heading,0],[t+travel,*b,heading,0]])
        t += travel + dwell
        if not vehicle:
            frames.append([t-2,*b,heading,0])
            heading = 180 + heading if heading < 180 else heading - 180
        a,b = b,a
    return clip(frames)


def free_aisles(scene):
    # Exclude the swept bounds of all existing vehicles, pedestrians and loads.
    occupied = []
    for track in scene['tracks'].values():
        occupied.extend(envelope(a[1:],b[1:]) for a,b in zip(track,track[1:]))
    for track in scene['people'].values():
        for a,b in zip(track,track[1:]):
            occupied.append((min(a[1],b[1])-.35,min(a[2],b[2])-.35,
                             max(a[1],b[1])+.35,max(a[2],b[2])+.35))
    for job in scene['events']:
        for x,y in (job['from_m'],job['to_m']):
            occupied.append((x-.55,y-.55,x+.55,y+.55))
    corridors = []
    for col,value in enumerate(scene['grid'][10]):
        if value != -5:
            continue
        for offset in (-1,1):
            x = round(1.1*(col+offset+.5),2)
            spans = [(c-.5,d+.5) for l,c,r,d in occupied if l-.5 <= x <= r+.5]
            for start,stop in ((7,30),(37,61)):
                low = start
                for y in range(start,stop+1):
                    if y == stop or any(c <= y and d >= y-1 for c,d in spans):
                        if y-low >= 6:
                            if y-low >= 16:
                                mid = (y+low)//2
                                corridors.extend([((x,low),(x,mid-1)),((x,mid+1),(x,y-1))])
                            else:
                                corridors.append(((x,low),(x,y-1)))
                        low = y+1
    return sorted(corridors, key=lambda p: -math.dist(*p))


def routes(scene):
    site = scene['site']
    if site == 'A02':
        # The western part is used by the original receiving traffic.
        trucks = [((55,24.5),(166,24.5))]
        walks = [((55+7*i,y),(60+7*i,y)) for i in range(16) for y in (84.7,55.3,25.9)]
    elif site == 'A03':
        trucks, walks = [], free_aisles(scene)
    else:
        # Two service lanes east of the pickers and seven aisles in the south.
        trucks = [((x,y),(x,y+20)) for x in (61,65) for y in (22,49)]
        walks = [((x,y),(x+5,y)) for y in (23.47,26.47,29.47,32.46,35.46,38.46)
                 for x in (5,12,19,26,33,40,47)]
    return trucks, walks


def populate(source, site):
    scene = dict(source, site=site, duration_s=HOUR, format=f"mt.{site.lower()}.hour.v1")
    # Keep planned event times for unfinished jobs, but never play future motion.
    loads = {}
    for event in source['events']:
        if event['leg'] != 'in':
            continue
        cargo = event['cargo']
        keys,begin,end = carried_track(source,cargo)
        if begin <= HOUR:
            loads[str(cargo)] = [clip(keys),begin,end if end and end <= HOUR else None]
    scene['load_tracks'] = loads
    for key in ('people','tracks'):
        scene[key] = {k:clip(v) for k,v in source[key].items()}
    scene.pop('checks',None)
    trucks,walks = routes(scene)
    scene['anchors_m'] = ROOF
    scene['supplemental'] = []
    for group,letter,count,paths in [('tracks','F',4,trucks),('people','P',50,walks)]:
        ids = [f'{letter}{n}' for n in range(1,count+1) if f'{letter}{n}' not in scene[group]]
        if len(ids)>len(paths):
            raise ValueError(f'Only {len(paths)} clear routes for {len(ids)} extra {group}')
        for name,(a,b) in zip(ids,paths):
            scene[group][name] = patrol(a,b,int(name[1:]),letter=='F')
            scene['supplemental'].append(name)
    return scene


def build(key, root=PROJECT/'outputs'):
    from environments.warehouse.paper import build_paper
    from environments.warehouse.shoe import build_shoe
    from environments.warehouse.routes import library_hashes
    from environments.warehouse.site_export import MODELS, LIB
    site = SITES[key]
    original = root / ORIGINAL[site]
    folder = root / key
    if folder.exists():
        raise FileExistsError(folder)
    if (original/'schedule.json').is_file():
        source = load_hour(original)
    else:
        source = {'A02':build_paper,'A03':lambda:build_hour(storage='COL',traffic='priority'),
                  'A05':build_shoe}[site]()
    scene = populate(source,site)
    clip_name = site+'_hour.usda'
    text = make_usd(scene,folder)
    if len(text.encode('utf8')) > 16*1024**2:
        raise ValueError('USD exceeds the replay transfer limit')
    if site == 'A03':
        assets = {k.removesuffix('.usda'):v for k,v in library_hashes().items()}
    else:
        names = [site,*('library/'+name for name in MODELS[site])]
        assets = {key:fingerprint(LIB/(key+'.usda')) for key in names}
    folder.mkdir(parents=True)
    (folder/clip_name).write_text(text,encoding='utf8',newline='\n')
    (folder/'schedule.json').write_text(json.dumps(scene,separators=(',',':')),encoding='utf8')
    info = dict(site=site,base=key,format=scene['format'],window_s=HOUR,inputs=source['input_sha256'],
                assets_sha256=assets,storage=source.get('storage'),supplemental=scene['supplemental'],
                assumptions=['Added actors follow kinematic patrols without extra task assignments.',
                             'Planned event times after the cutoff do not denote completed tasks.'],
                outputs_sha256={p:fingerprint(folder/p) for p in (clip_name,'schedule.json')})
    (folder/'provenance.json').write_text(json.dumps(info,indent=2),encoding='utf8')
    return folder


if __name__ == '__main__':
    for key in SITES:
        print(build(key))
