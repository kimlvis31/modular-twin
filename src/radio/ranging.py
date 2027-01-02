"""Range backends return range, completion offset, samples, airtime and ToF."""

from contextlib import ExitStack, contextmanager
import math
from collections import Counter
from time import perf_counter
import json
from collections import OrderedDict, namedtuple
import os
from pathlib import Path
import sys


def _wait(future, seconds, operation):
    """Keep host deadlines separate from simulated packet timeouts."""
    try:
        return future.result(timeout=seconds)
    except Exception as exc:
        # MATLAB has its own TimeoutError, distinct from the socket exception.
        if type(exc).__name__ != "TimeoutError":
            raise
        try:
            future.cancel()
        except Exception as cleanup:
            exc.add_note(str(cleanup))
        raise RuntimeError(f"MATLAB {operation} timed out after {seconds}s") from exc


def _dispatch(engines, keys, receiver, calls, gpu_batch=False):
    """Distribute only independent cache misses. Recover the caller's order."""
    count = min(len(engines),len(keys))
    if not count:
        return {}
    pending = []
    for index in range(count):
        group = keys[index::count]
        engine = engines[index]
        if len(group)==1:
            d,model,encoded,dwm = group[0]
            method = engine.mt_dwm if dwm else engine.mt_packet
            args = d,model,receiver,encoded
        else:
            method = engine.mt_batch
            if not gpu_batch and all(key[3] and key[2].startswith("{") for key in group):
                # Options already contain valid JSON. Keep the exact numeric text.
                rows = [json.dumps(dict(distance=d,model=model,dwm=True),allow_nan=False)[:-1]
                        + ',"settings":'+opts+'}' for d,model,opts,_ in group]
                args = "["+",".join(rows)+"]",receiver
            else:
                rows = [dict(distance=d,model=model,settings=opts,dwm=dwm)
                        for d,model,opts,dwm in group]
                args = json.dumps(rows,allow_nan=False),receiver
            if gpu_batch:
                args += (True,)
            calls["batches"] += 1
        calls["engine_calls"] += 1
        reply = method(*args,background=True)
        pending.append((group,reply))
    result = {}
    for group,reply in pending:
        raw = _wait(reply,300,"packet processing")
        items = [raw] if len(group)==1 else json.loads(raw)
        if gpu_batch and len(group)>1:
            calls["gpu_batches"] += items["batches"]
            calls["gpu_columns"] += items["columns"]
            items = items["rows"]
        if not isinstance(items,list) or len(items)!=len(group):
            raise ValueError("MATLAB batch length mismatch")
        result.update(zip(group,items))
    return result


@contextmanager
def ranging(backend, channel, receiver="peak", engines_count=None, gpu_fft=False, gpu_batch=False):
    gpu_fft = gpu_fft or gpu_batch
    if backend != "matlab":
        raise ValueError("MATLAB is required for UWB ranging")
    root = Path(os.environ.get("MATLAB_ROOT", r"C:\Program Files\MATLAB\R2026b"))
    lib = root / "extern/engines/python/dist"
    if lib.is_dir():
        sys.path.insert(0, str(lib))
    import matlab.engine
    count = int(os.environ.get("MT_MATLAB_ENGINES","1")) if engines_count is None else engines_count
    if not 1<=count<=8:
        raise ValueError("Select between 1 and 8 MATLAB engines")
    options = "-nodesktop -nosplash" + (" -singleCompThread" if count>1 else "")
    with ExitStack() as sessions:
        engines = []
        gpu_names = []
        for _ in range(count):
            worker = _wait(matlab.engine.start_matlab(options,background=True),180,"startup")
            sessions.callback(worker.quit)
            worker.addpath(str(Path(__file__).resolve().parent / "matlab"), nargout=0)
            if gpu_fft:
                try:
                    gpu_names.append(worker.eval("getfield(gpuDevice,'Name')"))
                except matlab.engine.MatlabExecutionError as exc:
                    raise RuntimeError("GPU FFT requires Parallel Computing Toolbox and a supported GPU") from exc
            engines.append(worker)
        engine = engines[0]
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
        if gpu_batch:
            calls.update(gpu_batches=0,gpu_columns=0)
        def clear():
            cache.clear()
            calls.update(dict.fromkeys(calls,0))
        profile = Counter()
        measure.profile = profile
        def packets(jobs):
            before = perf_counter()
            # Freeze hits before eviction, coalesce duplicates only within this leg.
            keys = []
            for d,model,opts in jobs:
                dwm = "channel_number" in opts
                if dwm and gpu_fft:
                    opts = dict(opts,gpu_fft=True)
                keys.append((float(d),model,json.dumps(opts,allow_nan=False,sort_keys=True),dwm))
            values = {k:cache[k] for k in keys if k in cache}
            missing = list(dict.fromkeys(k for k in keys if k not in values))
            start = perf_counter()
            fresh = _dispatch(engines,missing,receiver,calls,gpu_batch)
            profile["engine_s"] += perf_counter()-start
            for key,raw in fresh.items():
                decoded = raw if isinstance(raw,dict) else json.loads(raw)
                profile.update(decoded.pop("mt_cost",{}))
                values[key] = decoded
            calls["misses"] += len(missing)
            calls["hits"] += len(keys)-len(missing)
            result = [values[k].copy() for k in keys]
            for data in result:
                if data["status"]=="ok" and not (0<=data["tof_ns"]<1e6):
                    raise ValueError("Invalid packet timestamp")
            for key in keys:
                cache[key] = values[key]
                cache.move_to_end(key)
                if len(cache)>256:
                    cache.popitem(last=False)
            profile["packets_s"] += perf_counter()-before
            return result
        def packet(distance,model,settings):
            return packets([(distance,model,settings)])[0]
        measure.batch_slots = os.environ.get("MT_UWB_BATCH","1") != "0"
        measure.packet = packet
        measure.packets = packets
        measure.calls = calls
        measure.cache_info = lambda: info(calls["hits"],calls["misses"],256,len(cache))
        measure.cache_clear = clear
        measure.runtime = dict(matlab=engine.version(),engines=count,batch_slots=measure.batch_slots,
                               communications=engine.eval("getfield(ver('comm'),'Version')"))
        if gpu_fft:
            measure.runtime["gpu_fft"] = gpu_names
        if gpu_batch:
            measure.runtime["gpu_batch"] = True
        measure.exchange = exchange
        yield measure
