"""Map engine ports to the localization algorithm."""


class Adapter:
    def __init__(self, module):
        self.module = module

    def step(self, inputs):
        result = self.module.step(
            measurements=inputs["observations"],
        )
        return {"states": result}
