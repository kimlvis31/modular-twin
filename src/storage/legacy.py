"""Read-only audit rules for recordings made before device firmware."""
import math
from radio.device import AIR_NS

def ideal_times(cfg,poll):
    """Nominal TX clock. The reply offsets do not use propagation or decoder latency."""
    a,b = (1+x*1e-6 for x in cfg["radio_profile"]["clock_ppm"])
    response = poll+AIR_NS+math.ceil(100000/b)
    final = response+AIR_NS+math.ceil(150000/a)
    return poll,response,final
