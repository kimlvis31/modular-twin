"""Validate medium access settings and timing limits."""
from common.protocol import check


def validate(cfg):
    if "mac" not in cfg:
        return
    m = cfg["mac"]
    check(type(m.get("parallel_limit",1)) is int and 1<=m.get("parallel_limit",1)<=8,
          "Expected 1..8 simultaneous exchanges")
    check(all(type(m[k]) in (int,float) for k in
              ("tx_dbm","reference_loss_db","noise_dbm","path_exponent","min_sinr_db",
               "sleep_ma","wake_ma","process_ma")),"MAC values")
    check(m["path_exponent"]>0 and min(m[k] for k in ("sleep_ma","wake_ma","process_ma"))>=0,
          "State currents")
    check(all(type(m[k]) is int and m[k]>0 for k in ("wake_us","timeout_us","process_us")),
          "State duration")
    if cfg.get("radio_profile"):
        check(m["timeout_us"]+m["process_us"]<=7000,"Timeout crosses decision window")
    else:
        check(m["wake_us"]+max(m["timeout_us"]+cfg["energy"]["frame_us"],
              250+3*cfg["energy"]["frame_us"])+m["process_us"]<=1000,"Radio cycle exceeds slot")
