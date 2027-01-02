def create(*args):
    from hardware.engine import Interval
    return Interval(*args)

def clock_settings(clock):
    from hardware.engine import TICKS
    return dict(trim_ppm=clock.get("ppm",0),offset_ticks=clock.get("offset_ns",0)*TICKS)
