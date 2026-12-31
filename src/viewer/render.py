"""Render committed poses with a separate Isaac session. No radio or physics steps."""
from contextlib import ExitStack, contextmanager, closing
import time

from controller.session import Physics
from controller.connection import connection
from common.contracts import FRAME
from common.protocol import check
from storage.journal import read_db, read_header, at, replay


@contextmanager
def renderer(cfg,scene,summary,remote=None):
    profile = {k:cfg[k] for k in ("fleet","people","jobs","start_s","assets")}
    profile.update(scene_id="a03",view=False,render_only=True,recorded_scene=scene)
    params = dict(profile=profile,frame=FRAME,seed=cfg["seeds"][0],
                  clock=dict(physics_hz=60,ticks_per_window=60//cfg["rate_hz"]))
    with ExitStack() as stack:
        sock = stack.enter_context(connection("isaac",remote))
        worker = Physics(sock,summary["run_id"],"renderer",params,"isaac",summary["manifest_id"],scene)
        stack.callback(worker.close)
        yield worker


def capture(data,remote=None):
    started = time.perf_counter()
    with renderer(data["config"],data["scene"],data["summary"],remote) as worker:
        for frame in data["frames"]:
            frame["jpeg"] = worker.render(frame)
    return time.perf_counter()-started


def offline(args):
    from viewer.studio import save_record
    from storage.exports import parquet, video
    if args.parquet:
        return parquet(args.render_run,args.parquet)
    if args.mp4:
        return video(args.render_run,args.mp4,args.first,args.count,
                     (args.remote,args.port) if args.remote else None)
    check(args.record and not args.record.exists() and args.record.suffix==".mtr","New .mtr required")
    data = replay(args.render_run,args.first,args.count or 2400)
    remote = (args.remote,args.port) if args.remote else None
    seconds = capture(data,remote)
    save_record(args.record,data)
    return dict(frames=len(data["frames"]),render_s=seconds)


def watch(args):
    # Separate process. SQLite snapshots are read without holding a lock while rendering.
    from PySide6.QtCore import Qt,QTimer
    from PySide6.QtWidgets import QApplication,QLabel
    from PySide6.QtGui import QPixmap
    from base64 import b64decode
    app = QApplication.instance() or QApplication([])
    window = QLabel("Waiting for a committed frame…")
    window.setAlignment(Qt.AlignCenter)
    window.setWindowTitle("Modular Twin  /  Live")
    window.resize(960,540)
    window.show()
    cursor = -1
    with closing(read_db(args.watch_run)) as db:
        head,_ = read_header(db)
        remote = (args.remote,args.port) if args.remote else None
        with renderer(head["manifest"]["config"],head["scene"],head,remote) as worker:
            def update():
                nonlocal cursor
                try:
                    last = db.execute("SELECT max(k) FROM steps").fetchone()[0]
                    if last is None or last==cursor:
                        return
                    frame = at(db,last)
                    image = QPixmap()
                    check(image.loadFromData(b64decode(worker.render(frame))),"JPEG decode")
                    window.setPixmap(image.scaled(window.size(),Qt.KeepAspectRatio,Qt.SmoothTransformation))
                    window.setWindowTitle(f'Modular Twin  /  {frame["t"]:.2f} s')
                    cursor = last
                except Exception as exc:
                    timer.stop()
                    window.setText(str(exc))
            timer = QTimer(window)
            timer.timeout.connect(update)
            timer.start(100)
            app.exec()
