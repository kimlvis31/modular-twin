"""Lossless scheduled motion. Each linear segment defines every tick and intervening TX."""
from bisect import bisect_right
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import zlib

from common.protocol import check, digest
from environments.warehouse.usd_assets import tag_mount
from environments.warehouse.base import SITES, ROOF
from environments.warehouse.hour import pose_at
from environments.warehouse.hour_export import LIB, load_hour, load_pose
from environments.warehouse.sources import PROJECT, fingerprint
from storage.journal import read_db

FORMAT = "mt.physical.v1"


def describe(site, source):
    check(site in SITES and source["site"] == SITES[site], "Wrong base site")
    check(len(source["tracks"]) == 4 and len(source["people"]) == 50 and
          [tuple(p) for p in source["anchors_m"]] == list(map(tuple, ROOF)), "Unexpected mounts or actors")
    for track in (*source["tracks"].values(), *source["people"].values()):
        check(track and track[0][0] == 0 and track[-1][0] == source["duration_s"]
              and all(len(p)==5 and all(map(math.isfinite,p)) for p in track)
              and all(a[0]<b[0] for a,b in zip(track,track[1:])), "Missing or unordered actor trajectory")
    return dict(format=FORMAT, site=site, coordinate_system="warehouse XYZ, Z up",
                tick_hz=60, duration_ns=source["duration_s"]*10**9,
                units=["s","m","m","deg","m"], interpolation="linear, unwrapped yaw",
                velocity="forward segment slope, zero after last keyframe",
                tag_m=list(tag_mount()), anchors_m=source["anchors_m"],
                asset=fingerprint(LIB/(source["site"]+".usda")), schedule=digest(source))


def export(site, path, source=None):
    check(site in SITES, "Expected a base schedule")
    if source is None:
        source = load_hour(PROJECT/"outputs"/site)
    meta = describe(site,source)
    path = Path(path)
    check(path.suffix.lower() in (".db",".sqlite"), "Use a new physical SQLite file")
    data = json.dumps(source,separators=(",",":"),allow_nan=False).encode()
    path.touch(exist_ok=False)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE physical(metadata TEXT, motion BLOB, checksum TEXT)")
        db.execute("INSERT INTO physical VALUES(?,?,?)",
                   (json.dumps(meta),zlib.compress(data,1),digest(meta)))
    return meta


def load(path):
    with closing(read_db(path)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='live_motion'").fetchone():
            from storage.executed import executed
            from storage.journal import read_header
            head,end = read_header(db)
            cfg = head["manifest"]["config"]
            check(end and cfg.get("interactive") and end["steps"]==cfg["rate_hz"]*cfg["seconds"]
                  and digest(head["scene"])==head["manifest"]["scene_hash"]
                  and head["manifest_id"]=="m"+digest(head["manifest"])==end["manifest_id"],
                  "Expected a complete Interactive recording")
            source = executed(db,head["scene"],cfg,end["steps"])
            return dict(site=cfg["schedule_id"],run=end["run_id"],schedule=digest(source)),source
        rows = db.execute("SELECT * FROM physical").fetchmany(2)
        check(len(rows)==1,"Expected a single physical recording")
        metadata,blob,checksum = rows[0]
    meta = json.loads(metadata)
    check(digest(meta)==checksum and meta["format"]==FORMAT,"Invalid physical header")
    try:
        source = json.loads(zlib.decompress(blob))
    except zlib.error as exc:
        raise ValueError("Damaged physical recording") from exc
    check(meta==describe(meta["site"],source),"Changed physical recording or facility asset")
    return meta,source


def state(source,scene_ns):
    check(type(scene_ns) is int and 0<=scene_ns<=source["duration_s"]*10**9, "Outside physical recording")
    t = scene_ns/1e9
    actors = {}
    for name,track in (source["tracks"] | source["people"]).items():
        j = bisect_right(track,t,key=lambda p:p[0])
        velocity = [0.]*4
        if 0<j<len(track):
            a,b = track[j-1:j+1]
            velocity = [(v-u)/(b[0]-a[0]) for u,v in zip(a[1:],b[1:])]
        actors[name] = dict(pose=pose_at(track,t),velocity=velocity)
    return dict(scene_ns=scene_ns,actors=actors,
                cargo={key:load_pose(track,t) for key,track in source["load_tracks"].items()})
