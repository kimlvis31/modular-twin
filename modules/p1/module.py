"""Single-pair range-only baseline. A radial coordinate is not a map position."""


class Module:
    def __init__(self):
        self.latest = None

    def step(self, *, measurements, now, radios, bodies, valid_ns=350_000_000):
        for row in measurements:
            if row["pair"] != radios or row["status"] != "ok":
                continue
            if self.latest is None or row["measured_ns"] >= self.latest["measured_ns"]:
                self.latest = row
        if self.latest is None:
            return []
        row = self.latest
        valid = now - row["measured_ns"] <= valid_ns
        return [dict(estimate_id=f"e{now}-{row['obs_id']}", object_id=bodies[1],
                     basis_ns=row["measured_ns"], produced_ns=now,
                     frame_id="radial_" + radios[0], valid=valid,
                     p_m=[row["range_m"], 0., 0.] if valid else None, v_mps=None)]
