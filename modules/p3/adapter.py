"""Translate generic input ports to the baseline algorithm."""


class Adapter:
    def __init__(self, module):
        self.module = module

    def start(self, config, seed):
        self.cfg = config

    def save_state(self):
        return {"last_target":self.module.last_target}

    def load_state(self, state):
        self.module.last_target = state["last_target"]

    def on_boundary(self, context):
        self.ctx = context

    def step(self, inputs):
        return {"requests": self.module.step(tracks=inputs["states"], pair_risks=inputs["risks"],
                                             resources=inputs["resources"], context=self.ctx,
                                             radios=self.cfg["radios"], policy=self.cfg["policy"],
                                             periods=self.cfg.get("timing",{}).get("periods"))}
