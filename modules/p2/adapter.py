"""Translate generic input ports to the baseline algorithm."""


class Adapter:
    def __init__(self, module):
        self.module = module

    def start(self, config, seed):
        self.cfg = config

    def on_boundary(self, context):
        self.ctx = context

    def step(self, inputs):
        return {"risks": self.module.step(tracks=inputs["states"], now=self.ctx["t0_ns"],
                                          bodies=self.cfg["bodies"], threshold=self.cfg["threshold_m"])}
