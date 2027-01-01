"""Portable, seekable A03 USD clip and its dataset provenance. No research services."""
import csv
import json
import os
from pathlib import Path

from environments.warehouse.hour import DEAD, HOUR, OFFSET, VEHICLES, inventory, pose_at, status, summary, unit
from environments.warehouse.sources import PROJECT, fingerprint

from environments.warehouse.usd_assets import LIB, HIDE, cargo_asset, stock_poses, load_pose, FPS, SWING, Gait


def load_hour(folder):
    folder=Path(folder)
    info=json.loads((folder/'provenance.json').read_text(encoding='utf8'))
    path=folder/'schedule.json'
    if fingerprint(path)!=info['outputs_sha256']['schedule.json']:
        raise ValueError('The schedule does not match its manifest.')
    scene=json.loads(path.read_text(encoding='utf8'))
    site=scene.get('site','A03')
    if (site not in ('A02','A03','A05') or scene['format']!=f'mt.{site.lower()}.hour.v1'
            or info['format']!=scene['format']):
        raise ValueError('Unsupported warehouse schedule format.')
    return scene


def clock(scene):
    return sorted({0, HOUR, scene['duration_s']} |
                  {e[k] for e in scene['events'] for k in e if k.endswith('_s')})


def carried_track(scene, cargo):
    """Hold each load at the fork contact transform between successive jobs."""
    if 'load_tracks' in scene:
        return scene['load_tracks'].get(str(cargo), ([], HOUR+1, None))
    keys = []
    legs = [e for e in scene['events'] if e['cargo']==cargo]
    for e in legs:
        frames=scene['tracks'][e['truck']]
        segment=[f for f in frames if e['picked_s']<=f[0]<=e['dropped_s']]
        correction = 0 if not keys else keys[-1][3]-segment[0][3]
        for t,x,y,yaw,h in segment:
            keys.append([t,x,y,yaw+correction,round(max(0,h-DEAD),7)])
    if legs[0].get('feeder'):
        # Slide the load along an assumed right-angle transfer between the corner and staging.
        t=legs[0]['start_s']
        a=keys[0][3]
        keys[:0]=[[t,.7,101.5-OFFSET,a,0],[t+3,4.,101.5-OFFSET,a,0],[t+8,4.,97.3-OFFSET,a,0]]
        return keys,t,None
    return keys,legs[0]['present_s'],legs[-1]['cleared_s'] if len(legs)>1 else None


def samples(kind,field,frames,fn,*,ticks=False):
    values=',\n'.join(f'            {f[0] if ticks else round(f[0]*FPS)}: {fn(f)}' for f in frames)
    return f'        {kind} xformOp:{field}.timeSamples = {{\n{values}\n        }}'


def motion(frames,load=False):
    move=samples('double3','translate',frames,
                 lambda f:f'({f[1]}, {f[2]}, {f[4] if load else 0})')
    turn=samples('float','rotateZ',frames,lambda f:f[3])
    extra = [f'        double3 xformOp:translate:tines = ({OFFSET},0,0)'] if load else []
    ops='"xformOp:translate", "xformOp:rotateZ"'+(', "xformOp:translate:tines"' if load else '')
    return [move,turn,*extra,'        uniform token[] xformOpOrder = ['+ops+']']


def gait(frames):
    keys = Gait(frames).samples()
    yield '        over "Body"'
    yield '        {'
    for part,angle in SWING.items():
        yield f'            over "{part}"'
        yield '            {'
        yield samples('float','rotateY',keys,lambda k:angle*k[1],ticks=True)
        yield '                uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:rotateY"]'
        yield '            }'
    yield '        }'


def make_usd(scene,output):
    site=scene.get('site','A03')
    view={'A02':(87.5,51.8,180),'A03':(48.95,34.1,117),'A05':(35,40,122)}[site]
    def ref(name):
        path=os.path.relpath(LIB/(name+'.usda'),output).replace(os.sep,'/')
        if '@' in path:
            raise ValueError('Use an output path without @')
        return '@'+path+'@'
    lines=['#usda 1.0','(', '    defaultPrim = "Hour"', '    upAxis = "Z"', '    metersPerUnit = 1',
           f'    timeCodesPerSecond = {FPS}',f'    framesPerSecond = {FPS}',
           '    startTimeCode = 0',f'    endTimeCode = {FPS*scene["duration_s"]}',')',
           'def Xform "Hour"','{',
           f'    def Xform "Facility" (prepend references = {ref(site)})','    {']
    for child in HIDE[site]:
        lines.append(f'        over "{child}" (active = false) {{}}')
    lines.extend(['    }','    def Camera "Plan"','    {',
                  '        float focalLength = 33','        float horizontalAperture = 36',
                  '        float verticalAperture = 24','        float2 clippingRange = (0.05, 500)',
                  f'        double3 xformOp:translate = {view}',
                  '        uniform token[] xformOpOrder = ["xformOp:translate"]','    }'])
    if site=='A02':
        for cell,model,(x,y,_) in stock_poses(scene):
            lines.extend([f'    def Xform "{cell}" (prepend references = {ref("library/"+model)}',
                          '        instanceable = true)',
                          '    {',f'        double3 xformOp:translate = ({x:.1f},{y:.1f},0)',
                          '        uniform token[] xformOpOrder = ["xformOp:translate"]','    }'])
    for name,frames in scene['tracks'].items():
        lines.extend([f'    def Xform "{name}" (prepend references = {ref("library/Forklift")})',
                      '    {',*motion(frames),'        over "Chassis"','        {',
                      '            over "Lift"','            {',
                      samples('double3','translate',frames,lambda f:f'(0,0,{f[4]})'),
                      '            }','        }'])
        for i,(x,y,z) in enumerate(scene.get('anchors_m',()),1):
            lines.extend([f'        def Cube "Anchor{i}"','        {',
                          '            double size = 1',
                          f'            double3 xformOp:translate = ({x},{y},{z})',
                          '            double3 xformOp:scale = (0.10,0.10,0.075)',
                          '            uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]',
                          '            color3f[] primvars:displayColor = [(0.01,0.75,0.92)]','        }'])
        lines.append('    }')
    for name,frames in scene.get('people',{}).items():
        lines.extend([f'    def Xform "{name}" (prepend references = {ref("library/Worker")})',
                      '    {',*motion(frames),*gait(frames),'    }'])
    for e in scene['events']:
        if e['leg']!='in':
            continue
        k=e['cargo']
        keys,begin,end=carried_track(scene,k)
        if not keys:
            continue
        show=['0: "invisible"',f'{begin*FPS}: "inherited"'] if begin else ['0: "inherited"']
        if end is not None:
            show.append(f'{end*FPS}: "invisible"')
        model='library/'+cargo_asset(site)
        lines.extend([f'    def Xform "Cargo_{k}" (prepend references = {ref(model)})',
                      '    {','        token visibility.timeSamples = {'+', '.join(show)+'}',
                      *motion(keys,True),'    }'])
    return '\n'.join(lines+['}',''])


def export_hour(scene,folder):
    folder=Path(folder).resolve()
    if folder.exists() and any(folder.iterdir()):
        raise ValueError('Choose a new or empty output directory. Existing replays are preserved.')
    names=['A03','library/Forklift','library/Freight','library/Pallet','library/Inbound','library/Outbound']
    if scene.get('people'):
        names.append('library/Worker')
    assets={name:fingerprint(LIB/(name+'.usda')) for name in names}
    clip=make_usd(scene,folder)
    folder.mkdir(exist_ok=True,parents=True)
    def save_csv(name,fields,rows):
        with (folder/(name+'.csv')).open('x',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
    events=scene['events']
    save_csv('tasks',[*events[0],'at_3600'],
             (dict(e,at_3600=status(e,HOUR)) for e in events))
    save_csv('timeline',list(summary(scene,0)),(summary(scene,t) for t in clock(scene)))
    def positions():
        for name,track in scene['tracks'].items():
            for t,x,y,yaw,lift in track:
                yield dict(truck=name,time_s=t,x_m=x,y_m=y,yaw_deg=yaw,lift_m=lift)
    save_csv('trajectories',['truck','time_s','x_m','y_m','yaw_deg','lift_m'],positions())
    if scene.get('people'):
        save_csv('pedestrians',['worker','time_s','x_m','y_m','yaw_deg'],
                 (dict(worker=k,time_s=t,x_m=x,y_m=y,yaw_deg=a)
                  for k,f in scene['people'].items() for t,x,y,a,_ in f))
        save_csv('walks',list(scene['walks'][0]),scene['walks'])
        save_csv('yields',['source_index','truck','worker','kind','begin_s','end_s','conflict_s'],
                 scene['yields'])
    def stock():
        for t in sorted({HOUR,scene['duration_s']}):
            states=inventory(events,t)
            for e in events:
                if e['leg']=='in':
                    key=e['cargo']
                    state=states[key]
                    yield dict(time_s=t,cargo=key,location=state,
                               row=e['row'] if state=='stored' else '',col=e['col'] if state=='stored' else '')
    save_csv('inventory',['time_s','cargo','location','row','col'],stock())
    (folder/'A03_hour.usda').write_text(clip,encoding='utf8')
    (folder/'schedule.json').write_text(json.dumps(scene,separators=(',',':')),encoding='utf8')
    info=dict(format=scene['format'],window_s=[0,HOUR],end_exclusive=True,source='A03_CROSSStacks',
              source_fields=['source_index','cargo','leg','dock','requested_s'],
              inputs=scene['input_sha256'],assets_sha256=assets,
              assumptions=['Empty start avoids double counting key 1 at time zero.',
                           'Docks numbered left to right: 1-19 inbound, 20-40 outbound.',
                           'Four synthetic trucks. No people, UWB or dynamic physics.',
                           'All storage, allocation, poses and times except requested_s are synthesized.',
                           'Waiting cargo remains outside until presented at the dock.',
                           'One slot per inbound load, no reuse. Piecewise straight motion with pivot turns.'],
              position='metres; Z up; yaw in degrees; linear interpolation between pose keys',
              at_hour=summary(scene,HOUR),final=summary(scene,scene['duration_s']),
              last_drop_s=max(e['dropped_s'] for e in events),
              outputs_sha256={p.name:fingerprint(p) for p in sorted(folder.iterdir()) if p.is_file()})
    if scene.get('storage'):
        info.update(storage=scene['storage'],traffic=scene['traffic'])
        if scene['storage']=='CTD':
            info['source_fields'].append('delivery destination dock (JSON index 4)')
        if scene.get('people'):
            info['assumptions'][2]='Four synthetic trucks and eight synthetic pedestrians. No UWB or dynamic physics.'
            info['assumptions']+=['Dock preparation 12 s, walking up to 1 m/s, two patrols every 240 s.',
                                  'Offline pedestrian priority, 0.55 m half-width per person and 0.12 m clearance.']
    (folder/'provenance.json').write_text(json.dumps(info,indent=2)+'\n',encoding='utf8')
    return info


def compare_people(folder):
    """Only export the two complete scenes. Prep is a timing control with no traffic."""
    from environments.warehouse.hour import build_hour
    folder=Path(folder)
    if folder.exists() and any(folder.iterdir()):
        raise ValueError('Choose an empty directory for the A03 comparison.')
    results=[]
    for storage in ('COL','CTD'):
        for traffic in ('none','prep','priority'):
            scene=build_hour(storage=storage,traffic=traffic)
            jobs=scene['events']
            h=summary(scene,HOUR)
            stops=[r for r in scene.get('yields',[]) if r['kind']=='aisle']
            travel=sum(abs(b[1]-a[1])+abs(b[2]-a[2]) for f in scene['tracks'].values()
                       for a,b in zip(f,f[1:]))
            results.append(dict(storage=storage,traffic=traffic,at_3600=h['completed'],
                                inbound=h['inbound_done'],outbound=h['outbound_done'],
                                final_count=summary(scene,scene['duration_s'])['completed'],
                                last_drop_s=max(e['dropped_s'] for e in jobs),end_s=scene['duration_s'],
                                distance_m=round(travel,2),holds=len(stops),
                                hold_truck_s=sum(w['end_s']-w['begin_s'] for w in stops),
                                dispatch_retries=len(scene.get('yields',[]))-len(stops)))
            if traffic=='priority':
                export_hour(scene,folder/storage)
    with (folder/'comparison.csv').open('x',encoding='utf-8-sig',newline='') as f:
        table=csv.DictWriter(f,fieldnames=list(results[0]))
        table.writeheader()
        table.writerows(results)
    return results
