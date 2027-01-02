"""Explicit DWM3001CDK simulation assumptions, excluding the debugger and USB supply."""
from common.protocol import check

AIR_NS = 133783  # 267136 samples at 1.9968 GHz, BPRF code 9, no STS, 32 bytes
FREQUENCIES = {5:6489.6e6,9:7987.2e6}
BANDWIDTH = 499_200_000
MAX_SUBBANDS = 2048  # In-band bins in the 8192-point, 4x sampled receiver filter.
DEFAULT_SUBBANDS = 5
FREQUENCY_MODELS = {"center":"Center Frequency","carrier":"Carrier Frequency",
                    "subband":"Sub-band Division"}
CURRENTS = {5:(40.,18.),9:(45.,32.)}


def frequency_plan(channel,carrier_hz,model="center",count=None):
    """Absolute evaluation frequencies for one frozen transmission."""
    check(model in FREQUENCY_MODELS,"Unknown frequency model")
    center = FREQUENCIES[channel]
    if model=="subband":
        count = DEFAULT_SUBBANDS if count is None else count
        check(type(count) is int and 1<=count<=MAX_SUBBANDS,"Invalid sub-band count")
        frequencies = [center + BANDWIDTH*(2*i+1-count)/(2*count) for i in range(count)]
    else:
        check(count is None,"Sub-band count requires subband mode")
        frequencies = [carrier_hz if model=="carrier" else center]
    return dict(model=model,center_hz=center,bandwidth_hz=BANDWIDTH,frequencies_hz=frequencies)


def configure(cfg):
    device = cfg.get("device")
    if device is None:
        return
    ch = device["channel"]
    check(type(ch) is int and ch in FREQUENCIES and
          device==dict(model="DWM3001CDK",channel=ch,psdu_bytes=32,preamble=64,code=9,sts=0),
          "Expected DWM3001CDK BPRF channel 5/9, 64 symbols, code 9, 32 bytes, no STS")
    check(all(k in cfg for k in ("radio_profile","mac","propagation")),"Missing DWM link settings")
    profile = cfg["radio_profile"]
    check(profile.get("equalizer") in ("peak","lms","mmse","rake","hybrid") and
          type(profile.get("taps")) is int and 9<=profile["taps"]<=257 and profile["taps"]%2,
          "Expected a data receiver and an odd FIR length from 9 to 257")
    mac = cfg["mac"]
    check(mac.get("interference") in ("waveform","power"),"Interference model")
    check(mac["interference"]=="power" or cfg["propagation"]["mode"]=="ray","Waveform interference requires ray paths")
    check(type(mac.get("rx_guard_us")) is int and 0<=mac["rx_guard_us"]<=min(50,mac["wake_us"]),
          "RX guard duration")
    check(type(mac.get("board_ma")) in (int,float) and mac["board_ma"]>=0,"Board current")
    check(cfg["energy"]["frame_us"]==134,"DWM frame_us must be 134")
    tx,idle = CURRENTS[ch]
    if mac.get("current_source","module")=="module":
        cfg["energy"].update(tx_ma=tx,rx_ma=tx,idle_ma=idle)
        mac.update(sleep_ma=.00085,wake_ma=6,process_ma=idle)
    else:
        check(mac["current_source"]=="measured","Current source")
    cfg["propagation"]["carrier_hz"] = FREQUENCIES[ch]


def diagnostics(stats):
    n = stats["packets"]
    return dict(fallback=stats["fallback"],rescued=stats["rescued"],
                rake_attempts=stats["rake_attempts"],rake_rescued=stats["rake_rescued"],
                packets=n,received=stats["packet_ok"],bits=stats["bits"],
                bit_errors=stats["bit_errors"],decoded_packets=stats["decoded_packets"],
                ber=stats["bit_errors"]/stats["bits"] if stats["bits"] else None,
                per=1-stats["packet_ok"]/n if n else None,
                by_leg={name:dict(attempts=stats[name],failures=stats[name+"_fail"])
                        for name in (("frame",) if stats["frame"] else ("poll","response","final"))})
