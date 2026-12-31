"""Range backends return range, completion offset, samples, airtime and ToF."""

from contextlib import contextmanager
import math
import json
from collections import OrderedDict, namedtuple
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
        engine.addpath(str(Path(__file__).resolve().parent / "matlab"), nargout=0)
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
        cache = OrderedDict()
        info = namedtuple("CacheInfo","hits misses maxsize currsize")
        calls = dict(engine_calls=0,batches=0,misses=0,hits=0)
        def clear():
            cache.clear()
            calls.update(dict.fromkeys(calls,0))
        def packets(jobs):
            # Freeze hits before eviction, coalesce duplicates only within this leg.
            keys = [(float(d),model,json.dumps(opts,allow_nan=False,sort_keys=True),
                     "channel_number" in opts) for d,model,opts in jobs]
            values = {k:cache[k] for k in keys if k in cache}
            missing = list(dict.fromkeys(k for k in keys if k not in values))
            if len(missing)>1:
                rows = [dict(distance=d,model=model,settings=encoded,dwm=dwm)
                        for d,model,encoded,dwm in missing]
                raw = json.loads(engine.mt_batch(json.dumps(rows,allow_nan=False),receiver))
                if not isinstance(raw,list) or len(raw)!=len(missing):
                    raise ValueError("MATLAB batch length mismatch")
                values.update(zip(missing,raw))
                calls["batches"] += 1
            elif missing:
                d,model,encoded,dwm = missing[0]
                method = engine.mt_dwm if dwm else engine.mt_packet
                values[missing[0]] = method(d,model,receiver,encoded)
            calls["engine_calls"] += bool(missing)
            calls["misses"] += len(missing)
            calls["hits"] += len(keys)-len(missing)
            result = [json.loads(values[k]) for k in keys]
            for data in result:
                if data["status"]=="ok" and not (0<=data["tof_ns"]<1e6):
                    raise ValueError("Invalid packet timestamp")
            for key in keys:
                cache[key] = values[key]
                cache.move_to_end(key)
                if len(cache)>256:
                    cache.popitem(last=False)
            return result
        def packet(distance,model,settings):
            return packets([(distance,model,settings)])[0]
        measure.packet = packet
        measure.packets = packets
        measure.calls = calls
        measure.cache_info = lambda: info(calls["hits"],calls["misses"],256,len(cache))
        measure.cache_clear = clear
        measure.runtime = dict(matlab=engine.version(),communications=engine.eval("getfield(ver('comm'),'Version')"))
        measure.exchange = exchange
        yield measure
    finally:
        engine.quit()
