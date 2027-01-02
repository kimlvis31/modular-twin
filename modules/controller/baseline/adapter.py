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

    def open_port(self,name,port,baud):
        return self.module.open_port(name,port,baud)

    def schedule(self,k):
        return self.module.schedule(k)

    def decode(self,name,payload,decoder,inventory):
        return decoder(name,payload,deepcopy(inventory))

    def encode(self,name,command):
        return command

    @staticmethod
    def independent(options):
        return bool(options.get("period_windows")) and not options.get("feedback_dependent",False)

    def calendar(self):
        return self.module.cfg["period"] or None
