"""A receive-only server that does not require range estimates or request ports."""
class Module:
    def start(self,cfg):
        self.state = {"messages":0}

    def handle(self,event):
        if event["kind"]=="wifi":
            self.state["messages"] += 1
            yield dict(op="publish",topic="traffic",value=dict(source=event["source"],
                       bytes=len(event["payload"]),messages=self.state["messages"]))
