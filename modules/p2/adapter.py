"""Translate generic input ports to the baseline algorithm."""


class Adapter:
    def __init__(self, module):
        self.module = module

    def start(self, config, seed):
        self.cfg = config

    def save_state(self):
        return {}

    def load_state(self, state):
        if state:
            raise ValueError("Stateless baseline")

    def on_boundary(self, context):
        self.ctx = context

    def step(self, inputs):
        return {"risks": self.module.step(tracks=inputs["states"], now=self.ctx["t0_ns"],
                                          bodies=self.cfg["bodies"], threshold=self.cfg["threshold_m"],
                                          valid_ns=self.cfg.get("timing",{}).get("valid_ns",350_000_000))}
