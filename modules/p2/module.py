"""Demonstration proximity bands. No calibrated collision probabilities."""


class Module:
    def step(self, *, tracks, now, bodies, threshold, valid_ns=350_000_000):
        level = "unknown"
        if tracks and tracks[0]["valid"]:
            level = "high" if tracks[0]["p_m"][0] < threshold else "low"
        return [dict(risk_id=f"r{now}", body_pair=bodies, estimate_ids=[x["estimate_id"] for x in tracks],
                     evaluated_ns=now, valid_until_ns=(tracks[0]["basis_ns"]+valid_ns if level!="unknown" else now+valid_ns), level=level)]
