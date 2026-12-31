"""Save a local, self-describing first-hour replay in the existing native library."""
import csv
import json
from pathlib import Path

from .hour_export import make_usd,LIB
from .sources import PROJECT,fingerprint
from .paper import build_paper
from .shoe import build_shoe

MODELS={'A02':('Worker','Forklift','Inbound','Outbound','Stack1','Stack2','Stack3','Pallet','Paper'),
        'A05':('Worker','Cart','Rack','Bridge','Forklift')}


def export_site(site,output=None):
    folder=Path(output or PROJECT/'outputs'/f'{site.lower()}_hour').resolve()
    if folder.exists() and any(folder.iterdir()):
        raise ValueError('Existing recording preserved. Choose a new --hour-output folder.')
    scene={'A02':build_paper,'A05':build_shoe}[site]()
    scene['format']=f'mt.{site.lower()}.hour.v1'
    jobs=scene['events']
    assets={name:fingerprint(LIB/(name+'.usda')) for name in [site,*('library/'+m for m in MODELS[site])]}
    usd=make_usd(scene,folder)
    folder.mkdir(parents=True,exist_ok=True)

    def save(name,rows,fields=None):
        with (folder/(name+'.csv')).open('x',encoding='utf-8-sig',newline='') as f:
            writer=csv.writer(f)
            if fields:
                writer.writerow(fields)
                writer.writerows(rows)
            else:
                writer.writerow(rows[0])
                writer.writerows(r.values() for r in rows)

    save('tasks',jobs)
    save('trajectories',([k,*pose] for team in ('tracks','people') for k,track in scene[team].items()
                         for pose in track),['actor','second','x_m','y_m','yaw_deg','lift_m'])
    notes=['All actor poses, route choices, interaction and completion times are synthetic.',
           'One-second traffic decisions. Linear kinematic playback. No radio, contact dynamics or research policy.']
    totals=dict(requests=len(jobs),last_service_s=max(e['dropped_s'] for e in jobs),end_s=scene['duration_s'])
    if site=='A02':
        save('initial_inventory',scene.pop('initial_units'),['id','sku','row','col','level'])
        save('crossings',scene['yields'])
        notes+=['Assumed grid pitch 1.4 m. Synthetic stack layout clears approach rows and west spine.',
                'Three dedicated aisle trucks and three crossing pedestrians. Dock 1 uses a synthetic transfer.',
                'Each arrival has a new load ID. Inbound SKU counts and dock order preserved.']
        totals.update(placed_3600=sum(e['dropped_s']<=3600 for e in jobs),
                      initial=sum(n for r,c,n in scene['stock']),inbound=len(jobs),
                      holds=len(scene['yields']),hold_seconds=sum(e['wait_s'] for e in jobs))
    else:
        save('picks',scene['picks'])
        save('unmapped',scene['missing'])
        notes+=['Wave releases use the last customer-order creation time. Picking_Wave is authoritative for lines.',
                'Partial DWG geometry and inferred slot registration. Missing locations are not visited.',
                'Eight pseudonymous pickers. One-way S loop at up to 1 m/s. Each visit takes 3 s plus 1 s per unit.',
                'Source data by Rodrigo Furlan de Assis, doi:10.17632/pf2w725pw3.1, CC BY 4.0.']
        totals.update(mapped=len(scene['picks']),unmapped=len(scene['missing']),
                      full_waves=sum(not e['missing'] for e in jobs),
                      lines_3600=sum(p['done_s']<=3600 for p in scene['picks']),
                      full_waves_3600=sum(not e['missing'] and e['dropped_s']<=3600 for e in jobs))
    (folder/f'{site}_hour.usda').write_text(usd,encoding='utf8')
    (folder/'schedule.json').write_text(json.dumps(scene,separators=(',',':')),encoding='utf8')
    info=dict(site=site,format=scene['format'],origin=scene.get('origin',scene.get('origin_s')),
              window_s=[0,3600],end_exclusive=True,assumptions=notes,inputs=scene['input_sha256'],
              assets_sha256=assets,results=totals,outputs_sha256={p.name:fingerprint(p) for p in folder.iterdir()})
    (folder/'provenance.json').write_text(json.dumps(info,indent=2)+'\n',encoding='utf8')
    return folder,totals
