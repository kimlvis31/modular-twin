"""Translate local events to application calls. Persist only explicit state."""
from copy import deepcopy


class Adapter:
    def __init__(self,module):
        self.module = module

    def initialize(self,config):
        self.module.start(deepcopy(config))

    def handle(self,event):
        return list(self.module.handle(deepcopy(event)) or ())

    def save_state(self):
        return deepcopy(self.module.state)

    def load_state(self,state):
        self.module.state = deepcopy(state)

    def shutdown(self):
        pass
