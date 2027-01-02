"""Run-scoped diagnostic contracts shared by controller and RT workers."""
from common.protocol import check


def capture_span(span,seconds):
    if span is not None:
        fields = span.split(":")
        check(len(fields)==2 and all(s.isdecimal() for s in fields),"Expected BEGIN_NS:END_NS")
        span = list(map(int,fields))
        check(0<=span[0]<span[1]<=seconds*10**9 and span[1]-span[0]<=100_000_000,
              "I/Q interval must fit the run and cover at most 100 ms")
    return span


def settings(cfg,args):
    span = capture_span(getattr(args,"iq_events",None),cfg["seconds"])
    return dict(version=1,iq_ns=span,cargo_material=getattr(args,"cargo_material",None) or "wood",
                antenna="USD phase centers, vertical polarization, assumed CDK dipole cut",
                propagation="Frozen per TX. Sionna endpoint Doppler is diagnostic only",
                motion="Recorded/synthetic routes, kinematic brake ramp in Interactive",
                board="Uncalibrated simulation profile, clock and delay assumptions",
                power="dBm at TX reference and RX noise floor, no second path loss",
                capture="Complex baseband, interleaved float64 I then Q, base64")


def evidence(tracer,window,live):
    start = int(window.start_s*1e9)
    times = [start+t for t in window.times]
    frames = [window.snapshot(t) for t in times] if live else None
    return tracer.rpc(dict(contact=times,frames=frames))
