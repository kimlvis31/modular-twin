"""Reconstruct sparse, pair-specific clearance samples in the isolated RT environment."""
from contextlib import closing
from pathlib import Path
import sys

from common.protocol import check, digest, encode
from controller.interactive import LiveWindow
from radio.clearance import Survey
from radio.rt_scene import Warehouse
from storage.journal import read_db, read_header, unpack


class Pairs(Survey):
    """The observer records every qualifying pair, without changing the live solver."""

    def sample(self,ns,actors,clocks,result):
        self.timeline[ns] = {}
        super().sample(ns,actors,clocks,result)

    def observe(self,record):
        s = record["scene_ns"]
        key = record["truck"]+"/"+record["worker"]
        self.timeline[s][key] = record

    def interval(self,times,frames,radius):
        self.timeline = {}
        self.search_radius = radius
        self.evaluate(times,frames)
        return sorted(self.timeline.items())


def scan(path,radius,manifest_id):
    with closing(read_db(path)) as db:
        db.execute("BEGIN")
        h,end = read_header(db)
        m = h["manifest"]
        check(end and h["manifest_id"]==manifest_id=="m"+digest(m),"Unrecognized run")
        cfg,scene = m["config"],h["scene"]
        check(digest(scene)==m["scene_hash"],"Scene mismatch")
        world = Warehouse(Path(cfg["schedule_id"]),scene["schedule"],True)
        check(scene["usd_assets"]==world.hashes["assets"],"Archived USD differs from installed assets")
        s = Pairs(world,dict(cargo_material="wood"))
        origin = cfg["start_s"]*10**9
        for k,blob in db.execute("SELECT k,payload FROM steps ORDER BY k"):
            row = unpack(blob)
            window = LiveWindow(scene,row["poses"],cfg["start_s"],(None,{}))
            times = [origin+t for t in window.times]
            frames = [window.snapshot(t) for t in times] if cfg.get("interactive") else None
            samples = s.interval(times,frames,radius)
            # Each boundary belongs to the following window, including on recovery.
            data = [[ns-origin,hits] for ns,hits in samples[:-1]]
            sys.stdout.buffer.write(encode([k,data])+b"\n")
            sys.stdout.buffer.flush()


if __name__=="__main__":
    scan(sys.argv[1],float(sys.argv[2]),sys.argv[3])
