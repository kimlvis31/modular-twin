"""Request the next window when the selected sampling period is due."""


class Module:
    def __init__(self):
        self.last_target = 0  # bootstrap occupies window zero

    def step(self, *, tracks, pair_risks, resources, context, radios, policy):
        k = context["step_id"]
        level = pair_risks[0]["level"] if pair_risks else "unknown"
        period = 6 if policy == "fixed" else (2 if level == "high" else 9)
        if k + 1 - self.last_target < period or resources["remaining_slots"] < 1:
            return []
        self.last_target = k + 1
        start = context["t1_ns"]
        return [dict(request_id=f"q{k}", pair=radios, issued_ns=context["t0_ns"],
                     earliest_ns=start, deadline_ns=start+15_000_000, priority=1)]
