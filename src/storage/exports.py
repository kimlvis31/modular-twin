"""Bounded-memory exports from a completed SQLite experiment."""
from base64 import b64decode
from contextlib import closing
import subprocess
from common.protocol import check
from storage.journal import read_db, read_header, at


def parquet(source,target):
    import pyarrow as pa
    import pyarrow.parquet as pq
    check(target.suffix.lower()==".parquet","Use a .parquet destination")
    with closing(read_db(source)) as db:
        header,end = read_header(db)
        check(end is not None,"Finish or resume the run first")
        schema = pa.schema([
            ("step",pa.int64()),("scene_s",pa.float64()),("condition",pa.string()),
            ("pair",pa.string()),("reading_m",pa.float64()),("age_ns",pa.int64()),
            ("risk",pa.string()),("stale",pa.bool_()),("received",pa.int32()),
            ("requests",pa.int32()),("attempts",pa.int32()),("success",pa.int32()),
            ("collision",pa.int32()),("retries",pa.int32()),("airtime_ns",pa.int64())
        ],metadata={"run_id":header["run_id"],"manifest_id":header["manifest_id"]})
        batch = []
        total = 0
        with target.open("xb") as out, pq.ParquetWriter(out,schema,compression="zstd") as writer:
            for k in range(end["steps"]):
                frame = at(db,k)
                for label,res in frame["results"].items():
                    by_pair = {}
                    for a in res["attempts"]:
                        if a.get("pair"):
                            by_pair.setdefault(tuple(a["pair"]),[]).append(a)
                    for d in res["decisions"]:
                        attempts = by_pair.get(tuple(d["pair"]),[])
                        batch.append(dict(step=k,scene_s=frame["t"],condition=label,pair="/".join(d["pair"]),
                            reading_m=d["range_m"],age_ns=d["age_ns"],risk=d["risk"],stale=d["stale"],
                            received=len(d["received"]),requests=len(d["requests"]),attempts=len(attempts),
                            success=sum(a["status"]=="ok" for a in attempts),
                            collision=sum(a["status"]=="collision" for a in attempts),
                            retries=sum(a["retry"]>0 for a in attempts),
                            airtime_ns=sum(a["airtime_ns"] if "airtime_ns" in a else
                                sum({leg["tx_id"]:leg["air_ns"] for leg in a["legs"]}.values()) for a in attempts)))
                        total += 1
                        if len(batch)>=4096:
                            writer.write_table(pa.Table.from_pylist(batch,schema))
                            batch.clear()
            if batch:
                writer.write_table(pa.Table.from_pylist(batch,schema))
    return dict(rows=total,run_id=header["run_id"])


def video(source,target,first,count,remote=None):
    from imageio_ffmpeg import get_ffmpeg_exe
    from viewer.render import renderer
    check(first>=0 and (count is None or count>0),"Invalid video range")
    check(target.suffix.lower()==".mp4" and not target.exists(),"New .mp4 required")
    with closing(read_db(source)) as db:
        header,end = read_header(db)
        check(end is not None and first<end["steps"],"Completed run and valid starting step required")
        cfg = header["manifest"]["config"]
        stop = min(end["steps"],first+count) if count else end["steps"]
        args = [get_ffmpeg_exe(),"-nostdin","-v","error","-n","-f","image2pipe",
                "-framerate",str(cfg["rate_hz"]),"-vcodec","mjpeg","-i","pipe:0",
                "-an","-c:v","libx264","-pix_fmt","yuv420p","-crf","18","-movflags","+faststart",
                str(target.resolve())]
        with renderer(cfg,header["scene"],end,remote) as worker:
            with subprocess.Popen(args,stdin=subprocess.PIPE) as encoder:
                for k in range(first,stop):
                    encoder.stdin.write(b64decode(worker.render(at(db,k)),validate=True))
            check(encoder.returncode==0,"FFmpeg failed")
        return dict(frames=stop-first,fps=cfg["rate_hz"],run_id=header["run_id"])
