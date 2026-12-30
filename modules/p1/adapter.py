"""Translate generic input ports to the baseline algorithm."""


class Adapter:
    def __init__(self, module):
        self.module = module

    def start(self, config, seed):
        self.cfg = config

    def save_state(self):
        return {"latest":self.module.latest}

    def load_state(self, state):
        self.module.latest = state["latest"]

    def on_boundary(self, context):
        self.ctx = context

    def step(self, inputs):
        return {"states": self.module.step(measurements=inputs["observations"],
                                           now=self.ctx["t0_ns"], radios=self.cfg["radios"],
                                           bodies=self.cfg["bodies"],
                                           valid_ns=self.cfg.get("timing",{}).get("valid_ns",350_000_000))}
