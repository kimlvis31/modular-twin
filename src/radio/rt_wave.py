"""Generate noise-free reference RF-input equivalents without a receiver or MAC."""
import os
import sys
from pathlib import Path
import numpy as np


class MatlabIQ:
    def __init__(self,channel,seed):
        self.channel, self.seed = channel,seed

    def __enter__(self):
        root = Path(os.environ.get("MATLAB_ROOT",r"C:\Program Files\MATLAB\R2026b"))
        lib = root/"extern/engines/python/dist"
        if lib.is_dir() and str(lib) not in sys.path:
            sys.path.insert(0,str(lib))
        import matlab.engine
        self.matlab = matlab
        self.engine = matlab.engine.start_matlab("-nodesktop -nosplash")
        try:
            self.engine.addpath(str(Path(__file__).resolve().parent/"matlab"),nargout=0)
            self.version = self.engine.version()
        except BaseException:
            self.engine.quit()
            raise
        return self

    def __exit__(self,*exc):
        self.engine.quit()

    def render(self, groups, impulse=False):
        data = [[float(i),*r[:3]] for i,rows in enumerate(groups,1) for r in rows]
        # A zero-index sentinel keeps empty input two-dimensional across the engine bridge.
        rx,tx,fs,bank = self.engine.mt_rt_iq(float(self.channel),float(self.seed),
            self.matlab.double(data or [[0.,0.,0.,0.]]),float(len(groups)),impulse,nargout=4)
        # MATLAB Engine returns Python scalars for 1-by-1 arrays, including test pulses.
        def samples(x):
            y = np.asarray(x,dtype="<c8")
            if not np.isfinite(y).all():
                raise ArithmeticError("Nonfinite MATLAB waveform")
            return y
        signal = samples(rx).reshape(-1,len(groups))
        reference = samples(tx).ravel()
        taps = samples(bank).reshape(-1,len(groups))
        if len(signal)!=len(reference)+len(taps)-1:
            raise ValueError("MATLAB returned inconsistent filter output dimensions")
        return signal,reference,fs,taps
