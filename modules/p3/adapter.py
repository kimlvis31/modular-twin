"""Map engine ports to the adaptive sensing control algorithm."""


class Adapter:
    def __init__(self, module):
        self.module = module

    def step(self, inputs):
        result = self.module.step(
            tracks=inputs["states"],
            pair_risks=inputs["risks"],
            resources=inputs["resources"],
        )
        return {"requests": result}
