"""Range backends return range, completion offset, samples, airtime and ToF."""

from contextlib import contextmanager
import math
import json
import os
from pathlib import Path
import sys


def geometric(a, b, seed, model="ideal"):
    d = math.dist(a, b)
    tof = d * 1e9 / 299792458
    return d, math.ceil(250000 + 3 * tof), 0, 0, tof


@contextmanager
def ranging(backend, channel, receiver="peak"):
    if backend == "geometry":
        if channel != "ideal":
            raise ValueError("Industrial channels require MATLAB")
        yield geometric
        return
    root = Path(os.environ.get("MATLAB_ROOT", r"C:\Program Files\MATLAB\R2026b"))
    lib = root / "extern/engines/python/dist"
    if lib.is_dir():
        sys.path.insert(0, str(lib))
    import matlab.engine
    engine = matlab.engine.start_matlab("-nodesktop -nosplash")
    try:
        engine.addpath(str(Path(__file__).resolve().parent), nargout=0)
        def measure(a, b, seed, model=channel):
            result = engine.mt_range(matlab.double([a]), matlab.double([b]), model,
                                     float(seed), receiver, nargout=1)
            distance, delay, samples, air, tof = result[0]
            if not all(math.isfinite(v) and v >= 0 for v in (distance, delay, samples, air, tof)):
                raise ValueError("Invalid MATLAB output")
            return distance, int(delay), int(samples), int(air), tof
        def exchange(a,b,seed,model,settings):
            result = engine.mt_exchange(matlab.double([a]),matlab.double([b]),model,float(seed),
                                        receiver,json.dumps(settings,allow_nan=False),nargout=1)
            values = list(result[0])
            if len(values)!=12 or not all(math.isfinite(v) and v>=0 for v in values):
                raise ValueError("Invalid three-leg exchange")
            return values
        def packet(distance,model,settings):
            raw = engine.mt_packet(float(distance),model,receiver,json.dumps(settings,allow_nan=False))
            data = json.loads(raw)
            if data["status"]=="ok" and not (0<=data["tof_ns"]<1e6):
                raise ValueError("Invalid packet timestamp")
            return data
        measure.packet = packet
        measure.runtime = dict(matlab=engine.version(),communications=engine.eval("getfield(ver('comm'),'Version')"))
        measure.exchange = exchange
        yield measure
    finally:
        engine.quit()
