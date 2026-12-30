"""Translate generic input ports to the baseline algorithm."""


class Adapter:
    def __init__(self, module):
        self.module = module

    def start(self, config, seed):
        self.cfg = config

    def on_boundary(self, context):
        self.ctx = context

    def step(self, inputs):
        return {"requests": self.module.step(tracks=inputs["states"], pair_risks=inputs["risks"],
                                             resources=inputs["resources"], context=self.ctx,
                                             radios=self.cfg["radios"], policy=self.cfg["policy"])}
