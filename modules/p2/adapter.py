"""Map engine ports to the collision risk prediction algorithm."""


class Adapter:
    def __init__(self, module):
        self.module = module

    def step(self, inputs):
        result = self.module.step(
            tracks=inputs["states"],
        )
        return {"risks": result}
