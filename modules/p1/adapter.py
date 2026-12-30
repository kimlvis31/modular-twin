"""Translate generic input ports to the baseline algorithm."""


class Adapter:
    def __init__(self, module):
        self.module = module

    def start(self, config, seed):
        self.cfg = config

    def on_boundary(self, context):
        self.ctx = context

    def step(self, inputs):
        return {"states": self.module.step(measurements=inputs["observations"],
                                           now=self.ctx["t0_ns"], radios=self.cfg["radios"],
                                           bodies=self.cfg["bodies"])}
