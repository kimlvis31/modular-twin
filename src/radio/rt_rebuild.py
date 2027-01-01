"""Materialize selected RX waveforms from an immutable saved channel, without tracing."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time

from radio.rt_store import connect, digest, store, verify
from radio.rt_wave import MatlabIQ
from environments.warehouse.sources import fingerprint


def rebuild(source, output, start_ms=None, until_ms=None, tx=None, rx=None, resume=False):
    with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro",uri=True)) as src:
        if src.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='steps'").fetchone():
            from radio.rt_event_export import export
            return export(src,output,start_ms,until_ms,tx,rx,resume)
        raw,complete = src.execute("SELECT manifest,complete FROM rt_run").fetchone()
        m = json.loads(raw)
        if not complete or m["format"]!="mt.rt.v1":
            raise ValueError("A complete RT capture is required")
        if m["source"]["mt_rt_iq.m"] != fingerprint(Path(__file__).parent/"matlab/mt_rt_iq.m"):
            raise ValueError("Different MATLAB waveform definition")
        tx,rx = tx or m["tx"],rx or m["rx"]
        if (not set(tx)<=set(m["tx"]) or not set(rx)<=set(m["rx"])
                or len(set(tx+rx))!=len(tx+rx)):
            raise ValueError("Select unique recorded endpoints")
        if len(tx)*len(rx)>8:
            raise ValueError("Select up to eight simultaneous links for waveform export")
        lo = m["start_ns"] if start_ms is None else start_ms*1000000
        hi = m["stop_ns"] if until_ms is None else until_ms*1000000
        times = [t for t in range(m["start_ns"],m["stop_ns"],m["step_ns"]) if lo<=t<hi]
        if not times:
            raise ValueError("No recorded times in the requested interval")
        cfg = m['settings']
        with MatlabIQ(cfg["channel"],cfg["seed"]) as iq:
            m.update(start_ns=times[0],stop_ns=min(hi,m["stop_ns"]),tx=tx,rx=rx,paths_only=False,
                     matlab=iq.version,source_manifest_sha256=digest(raw.encode()),
                     source_db_sha256=fingerprint(source))
            db,offset = connect(output,m,times,len(tx)*len(rx),resume)
            with closing(db):
                for t in times[offset:]:
                    pose,stamp = src.execute("SELECT pose_json,pose_sha256 FROM frame WHERE t_ns=?",
                                             (t,)).fetchone()
                    if digest(pose.encode())!=stamp:
                        raise ValueError("Invalid pose hash")
                    pairs = {}
                    for a in tx:
                        for b in rx:
                            key,fc,status = src.execute("SELECT id,frequency_hz,status FROM rt_snapshot "
                                "WHERE t_ns=? AND tx=? AND rx=?",(t,a,b)).fetchone()
                            paths = src.execute("SELECT tau_s,gain_re,gain_im,interactions,theta_tx,phi_tx,"
                                "theta_rx,phi_rx,doppler_hz FROM rt_path WHERE snapshot=? ORDER BY ordinal",
                                (key,)).fetchall()
                            if status!=("ok" if paths else "no_path"):
                                raise ValueError("Inconsistent recorded link")
                            pairs[a,b] = [(d,x,y,json.loads(steps),*rest) for d,x,y,steps,*rest in paths]
                    start = time.perf_counter()
                    block = iq.render(list(pairs.values()))
                    store(db,t,json.loads(pose),pairs,fc,[block],(0.,0.,0.,time.perf_counter()-start))
                with db:
                    db.execute("UPDATE rt_run SET complete=1")
    return verify(output)


if __name__=="__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source",type=Path)
    p.add_argument("--output",required=True,type=Path)
    p.add_argument("--start-ms",type=int)
    p.add_argument("--until-ms",type=int)
    p.add_argument("--tx",nargs="+")
    p.add_argument("--rx",nargs="+")
    p.add_argument("--resume",action="store_true")
    print(json.dumps(rebuild(**vars(p.parse_args())),indent=2))
