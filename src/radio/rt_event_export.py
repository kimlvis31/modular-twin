"""Rebuild the desired waveform of each selected, committed packet at its own clock."""
import json
from pathlib import Path
from contextlib import closing
import sqlite3
import numpy as np

from common.protocol import check, digest
from environments.warehouse.sources import fingerprint
from radio.event_rt import module, ray_rows
from radio.rt_store import put_array
from radio.rt_wave import MatlabIQ
from storage.journal import read_header, unpack


# Exact pre-cache / post-cache source pairs, with LF and CRLF checkouts.
# Any further change requires a fresh waveform equivalence check.
_FILTER_UPGRADES = {
    "mt_event_rx.m": {
        "389f57cb93964bcaa4a2b9a79fa0cc05f5061f420f4d81392bfab36a620db2cd":
            "d4c5055b8674ba08f3a1471f09bd2d62a75d7bc0562d94c283aec96f4ef2c96e",
        "056946c17ef5409b66ecb93dd067a2e9434392ab290aae735ed73f43c56ab610":
            "8d3bf05c80eacdc7737739a528b9686b2bbdf54ae2deb0773e77bbe7d4fe9529",
    },
    "mt_band_rx.m": {
        "5a75c4496208560263f94c7efc93b74223ce4b54a235b1d5265e1230b6145ecf":
            "aa001ff30a00d082f37cf56dcc60f62da05b1c2bd669583e0959eb4cf995ddc9",
        "01cd5245f8363861c031f4278a2eab6d88a14b5f91c82958afa041d2892d795f":
            "299fc9cb2f7074b1d9eee98a83fa54af08f2412361b5f94c930eb6be40edf5f4",
    },
}


def selected(src,lo,hi,tx,rx):
    for blob,checksum in src.execute("SELECT payload,checksum FROM steps ORDER BY k"):
        step = unpack(blob)
        check(digest(step)==checksum,"Invalid step checksum")
        for label,results in step["results"].items():
            for attempt in results["attempts"]:
                for leg in attempt["legs"]:
                    t = leg["scene_ns"]
                    if not lo<=t<hi:
                        continue
                    if tx and module(leg["tx"]) not in tx:
                        continue
                    if rx and module(leg["rx"]) not in rx:
                        continue
                    yield label,attempt["id"],leg


def export(src,output,start_ms,until_ms,tx,rx,resume):
    check(not resume,"Choose a new event waveform export file")
    header,summary = read_header(src)
    meta = header["manifest"]
    check(summary and meta["clock"].get("radio_trigger") in ("mac_tx","fixed-tx-v1","firmware_tx"),"Expected a complete event simulation")
    check("m"+digest(meta)==header["manifest_id"],"Invalid event journal header")
    plan = meta["config"]["rt_events"].get("frequency_plan")
    split = plan and len(plan["frequencies_hz"])>1
    files = ["mt_dwm_frame.m","mt_event_rx.m","mt_event_iq.m"]
    if split:
        files.extend(["mt_band_rx.m","mt_band_iq.m"])
    for filename in files:
        path = Path(__file__).parent/"matlab"/filename
        recorded = meta["code"].get("src/radio/matlab/"+filename)
        current = fingerprint(path)
        check(current==recorded or current==_FILTER_UPGRADES.get(filename,{}).get(recorded),
              "Waveform implementation differs from the recorded version")
    channel = meta["config"]["device"]["channel"]
    lo = 0 if start_ms is None else start_ms*1000000
    hi = 3600*10**9 if until_ms is None else until_ms*1000000
    events = selected(src,lo,hi,tx,rx)
    first = next(events,None)
    check(first is not None,"No transmissions match these endpoints and scene times")
    from itertools import chain
    with MatlabIQ(channel,0) as engine:
        render = engine.engine.mt_band_iq if split else engine.engine.mt_event_iq
        output.parent.mkdir(parents=True,exist_ok=True)
        output.touch(exist_ok=False)
        with closing(sqlite3.connect(output)) as db, db:
            db.execute("CREATE TABLE capture(manifest TEXT)")
            db.execute("INSERT INTO capture VALUES(?)",(json.dumps(dict(format="mt.tx.iq.v1",
                source=header["manifest_id"],run=header["run_id"],channel=channel,frequency_plan=plan,
                reference="desired packet only, before receiver noise and interference",
                dtype="little-endian complex64, zlib",matlab=engine.version)),))
            db.execute("CREATE TABLE events(snapshot INTEGER PRIMARY KEY,condition TEXT,attempt TEXT,"
                       "phase TEXT,scene_ns INTEGER,tx_ns INTEGER,arrival_ns INTEGER,tx TEXT,rx TEXT,status TEXT)")
            db.execute("CREATE TABLE waveform(snapshot INTEGER,kind TEXT,fs_hz REAL,count INTEGER,"
                       "sha256 TEXT,samples BLOB,PRIMARY KEY(snapshot,kind))")
            for key,(label,attempt,leg) in enumerate(chain([first],events),1):
                rays = ray_rows(leg["propagation"])
                wave,signal,bank,fs = render(float(channel),float(leg["payload_seed"]),
                    float(leg["address"]),engine.matlab.double(rays),*([leg["payload"]] if "payload" in leg else []),nargout=4)
                db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?)",(key,label,attempt,leg["name"],
                    leg["scene_ns"],leg["tx_ns"],leg["arrival_ns"],module(leg["tx"]),module(leg["rx"]),leg["status"]))
                for kind,data in (("tx",wave),("cir",bank),("rx",signal)):
                    samples = np.asarray(data,dtype="<c8").ravel()
                    check(np.isfinite(samples).all(),"Invalid waveform samples")
                    put_array(db,key,kind,fs,samples)
    return dict(events=key,arrays=3*key,bytes=output.stat().st_size)
