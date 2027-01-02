"""Optional run telemetry. Keep operational data out of simulation inputs and hashes."""
from collections import deque
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Event, Lock, Thread
import time


def footprint(path):
    sizes = {}
    for suffix in ("", "-wal", "-shm"):
        try:
            sizes[suffix or "db"] = Path(str(path)+suffix).stat().st_size
        except FileNotFoundError:
            sizes[suffix or "db"] = 0
    return sizes


def memory():
    """Resident bytes of the controller and available physical memory."""
    if sys.platform == "win32":
        import ctypes as c
        kernel = c.WinDLL("kernel32")
        data = (c.c_uint64 * 8)()
        data[0] = c.sizeof(data)
        counters = (c.c_size_t * 10)()
        if (kernel.GlobalMemoryStatusEx(data) and
                kernel.K32GetProcessMemoryInfo(c.c_void_p(-1), counters, c.sizeof(counters))):
            # Two DWORDs precede PeakWorkingSetSize and WorkingSetSize.
            return counters[8 // c.sizeof(c.c_size_t)+1], data[2]
    elif sys.platform.startswith("linux"):
        rss = int(Path("/proc/self/statm").read_text().split()[1])*os.sysconf("SC_PAGE_SIZE")
        free = next(x.split()[1] for x in Path("/proc/meminfo").read_text().splitlines()
                    if x.startswith("MemAvailable:"))
        return rss, int(free)*1024
    return None, None


def gpu():
    try:
        data = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            timeout=3, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        return [int(x) for x in data.splitlines()]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


class Monitor:
    def __init__(self, args):
        self.viewer = getattr(args,"viewer_run",False)
        self.path = args.journal
        self.log = getattr(args, "run_log", None)
        self.limit = getattr(args, "journal_limit_mib", None)
        self.reserve = getattr(args, "reserve_mib", 0)
        self.start = time.monotonic()
        self.lock = Lock()
        self.stop = Event()
        self.history = deque(maxlen=6)
        self.peak_bytes = 0
        self.state = dict(phase="prepare", computed=0, committed=0, attempt=1)
        self.next_check = 0.
        self.error = None

    def __enter__(self):
        if self.log:
            self.stream = self.log.open("x", encoding="utf8", buffering=1)
        if self.log or self.viewer:
            self.thread = Thread(target=self.sample, daemon=True)
            self.thread.start()
        return self

    def __exit__(self, kind, error, tb):
        if self.log or self.viewer:
            self.stop.set()
            self.thread.join()
            try:
                cancelled = isinstance(error, RuntimeError) and str(error)=="Simulation cancelled"
                self.update("cancelled" if cancelled else "failed" if error else "done",
                            error=type(error).__name__ if error else self.error,
                            reason=str(error)[:250] if error else None)
            finally:
                if self.log:
                    self.stream.close()

    def update(self, phase=None, **fields):
        if self.viewer and phase:
            print("PHASE",phase,flush=True)
        if not (self.log or self.viewer):
            return
        with self.lock:
            self.state.update(fields)
            if phase and phase != self.state["phase"]:
                self.state["phase"] = phase
                self.history.clear()
                self.write("transition")

    def write(self, event, **fields):
        now = time.monotonic()
        data = dict(self.state, event=event, elapsed_s=round(now-self.start,4),
                    utc=datetime.now(timezone.utc).isoformat(), **fields)
        if data.get("rate_hz"):
            data["simulation_s"] = data["committed"]/data["rate_hz"]
        if self.path:
            sizes = footprint(self.path)
            self.peak_bytes = max(self.peak_bytes,sum(sizes.values()))
            data.update(files=sizes, bytes=sum(sizes.values()), peak_bytes=self.peak_bytes)
        if event=="sample" and self.state["phase"] in ("radio","record"):
            done = self.state["computed" if self.state["phase"]=="radio" else "committed"]
            left = self.state.get("total",0)-done
            if self.history and done <= self.history[-1][1]:
                self.history.clear()
            self.history.append((now,done,data.get("bytes",0)))
            if len(self.history)>=4 and left>0:
                intervals = list(zip(self.history,list(self.history)[1:]))
                rates = [(b-a)/(y-x) for (a,x,_),(b,y,_) in intervals]
                if "bytes" in data:
                    growth = max((end-begin)/(y-x) for (_,x,begin),(_,y,end) in intervals)
                    data["phase_projected_bytes"] = max(self.peak_bytes,
                                                         int(data["bytes"]+left*growth))
                data["phase_remaining_s"] = [round(left*min(rates),1),round(left*max(rates),1)]
        if self.viewer and event=="sample":
            print("REMAINING",data["phase"],*data.get("phase_remaining_s",()),flush=True)
        if self.log:
            self.stream.write(json.dumps(data, allow_nan=False)+"\n")

    def sample(self):
        try:
            while not self.stop.is_set():
                fields = {}
                if self.log:
                    rss, available = memory()
                    fields.update(controller_rss=rss,available_ram=available,gpu_used_mib=gpu(),
                                  free_disk=shutil.disk_usage(self.path.parent).free)
                with self.lock:
                    self.write("sample",**fields)
                self.stop.wait(5)
        except Exception as exc:
            self.error = type(exc).__name__

    def guard(self, force=False):
        if not self.path or not (self.limit or self.reserve):
            return
        now = time.monotonic()
        if force or now >= self.next_check:
            self.next_check = now+.25
            if self.limit and sum(footprint(self.path).values()) >= self.limit*2**20:
                raise OSError("Journal size threshold reached. Resume with a higher limit.")
            if self.reserve and shutil.disk_usage(self.path.parent).free < self.reserve*2**20:
                raise OSError("Disk reserve reached. Free space before resuming.")
