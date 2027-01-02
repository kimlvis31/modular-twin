"""Read-only comparisons and streaming, typed study exports."""
import csv
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
from random import Random
from statistics import fmean,variance

from common.protocol import check,digest
from evaluation.study import recording_hash
from storage.journal import read_db

FIELDS = ("episodes","eligible","contacts","detected","late","missed","unknown_episodes",
          "recall","precision","false_per_safe_pair_hour","unknown_fraction","min_episode_gap_m",
          "availability","mean_age_ns","max_outage_ns","pdr","delivery_p95_ns","crc_failure_rate",
          "energy_mj","mj_per_consumed","brake_episodes","stopped","completed","execution_s")
TABLES = ("episodes","alarms","brakes","timeline","jobs","attempts")


def runs(db):
    for ident,path,run,label,site,seed,raw,rules,summary,elapsed,version in db.execute(
            "SELECT id,source,run_id,condition,site,seed,manifest,rules,summary,elapsed,version FROM analyses"):
        m = json.loads(raw)
        s = json.loads(summary)
        cfg = dict(m["config"])
        cfg.pop("seeds")
        group = digest([version,rules,cfg,m["code"],m["execution"],m["receiver"],m["physics"],m["runtime"],
                        s["schedule_hash"]])
        yield dict(id=ident,source=path,run_id=run,condition=label,site=site,seed=seed,
                   radio_workers=m["execution"].get("rt_workers"),matlab_engines=m["runtime"].get("engines"),
                   programs=cfg.get("system",{}).get("modules",{}),
                   rules=json.loads(rules),profile=group,version=version,evaluation_s=elapsed,**s)


def describe(samples,independent=False):
    data = [x for x in samples if x is not None]
    n = len(data)
    out = dict(n=n,mean=fmean(data) if n else None,variance=variance(data) if n>1 else None,
               lower95=None,upper95=None)
    if n>=5 and independent:
        rng = Random(19)
        values = sorted(fmean(rng.choices(data,k=n)) for _ in range(2000))
        out.update(lower95=values[49],upper95=values[1949])
    return out


def groups(rows,independent=False):
    by = defaultdict(dict)
    for r in rows:
        # Replaying a seed or copying a file does not create another independent replicate.
        by[r["profile"]].setdefault(r["seed"],r)
    for profile,items in by.items():
        for metric in FIELDS:
            yield dict(profile=profile,site=next(iter(items.values()))["site"],metric=metric,
                       seeds=len(items),**describe([r[metric] for r in items.values()],independent))


def paired(left,right):
    keys = ("site","schedule_hash","origin_s","simulation_s","seed","rules","version")
    check(all(left[k]==right[k] for k in keys),"Unmatched scene, interval, seed or evaluation rules")
    fork = left["path_hash"]!=right["path_hash"]
    check(not fork or left["mode"]==right["mode"]=="interactive",
          "Changed motion requires two Interactive runs")
    return dict(reference=left["id"],candidate=right["id"],changed_path=fork,
                deltas={k:right[k]-left[k] if None not in (left[k],right[k]) else None for k in FIELDS})


def compare(rows,first,second,independent=False):
    check(first!=second,"Choose different profiles")
    pairs = []
    for p in (first,second):
        group = [r for r in rows if r["profile"]==p or r["id"]==p]
        seeds = {r["seed"]:r for r in group}
        check(group and len(seeds)==len(group),"Missing profile or duplicate seed. Use unique run IDs.")
        pairs.append(seeds)
    a,b = pairs
    common = sorted(a.keys() & b.keys())
    check(common,"No common seeds")
    results = [paired(a[k],b[k]) for k in common]
    return dict(seeds=common,unpaired=sorted(a.keys() ^ b.keys()),runs=results,
                statistics={key:describe([r["deltas"][key] for r in results],independent) for key in FIELDS})


def event(db,ident,number):
    row = db.execute("""SELECT source,condition,summary,detail FROM analyses JOIN episodes USING(id)
                        WHERE id=? AND number=?""",(ident,number)).fetchone()
    check(row,"Unknown episode")
    path,label,summary,detail = row
    check(recording_hash(Path(path))==json.loads(summary)["recording_hash"],"Source unavailable or changed")
    e = json.loads(detail)
    a = e["start_ns"] if e["alarm_ns"] is None else min(e["start_ns"],e["alarm_ns"])
    b = e["end_ns"]
    evidence = db.execute("""SELECT ns,kind,event,status,exchange_id,parent,detail FROM timeline
                             WHERE id=? AND pair=? AND ns>=? AND ns<? ORDER BY ns""",
                          (ident,e["pair"],a,b)).fetchall()
    return dict(source=path,condition=label,episode=e,evidence=evidence)


def flat(item):
    return {k:json.dumps(v,sort_keys=True) if isinstance(v,(dict,list)) else v for k,v in item.items()}


def write(folder,name,columns,records,kinds,cancel=None):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from evaluation.study import interrupted
    types = {"INTEGER":pa.int64(),"TEXT":pa.string(),"REAL":pa.float64(),"BOOL":pa.bool_()}
    schema = pa.schema([(key,types[tp]) for key,tp in zip(columns,kinds,strict=True)])
    count = 0
    with (folder/(name+".csv")).open("x",encoding="utf8",newline="") as f, \
          pq.ParquetWriter(folder/(name+".parquet"),schema) as parquet:
        writer = csv.writer(f)
        writer.writerow(columns)
        batch = []
        for record in records:
            writer.writerow(record)
            batch.append(dict(zip(columns,record,strict=True)))
            count += 1
            if len(batch)==2048:
                interrupted(cancel)
                parquet.write_table(pa.Table.from_pylist(batch,schema=schema))
                batch.clear()
        if batch:
            parquet.write_table(pa.Table.from_pylist(batch,schema=schema))
    return count


def export(path,folder,independent=False,cancel=None):
    folder = Path(folder)
    with closing(read_db(path)) as db:
        db.execute("BEGIN")
        rows = list(runs(db))
        check(rows,"No analyses in study")
        folder.mkdir(exist_ok=False)
        counts = {}
        extra = ("costs",) if db.execute("SELECT 1 FROM sqlite_master WHERE name='costs'").fetchone() else ()
        for table in TABLES+extra:
            info = db.execute(f"PRAGMA table_info({table})").fetchall()
            counts[table] = write(folder,table,[i[1] for i in info],db.execute(f"SELECT * FROM {table}"),
                                  [i[2] for i in info],cancel)
        for name,data in (("runs",rows),("statistics",list(groups(rows,independent)))):
            entries = [flat(row) for row in data]
            columns = list(entries[0])
            kinds = []
            for key in columns:
                types = {type(r[key]) for r in entries if r[key] is not None}
                kinds.append("TEXT" if str in types or key=="treatment" else "BOOL" if bool in types else
                             "REAL" if not types or float in types else "INTEGER")
            counts[name] = write(folder,name,columns,([r[k] for k in columns] for r in entries),kinds,cancel)
        meta = dict(schema=1,independent_seeds=independent,rows=counts,
                    manifests={x:json.loads(m) for x,m in db.execute("SELECT id,manifest FROM analyses")})
        (folder/"manifest.json").write_text(json.dumps(meta,indent=2),encoding="utf8")
        return counts
