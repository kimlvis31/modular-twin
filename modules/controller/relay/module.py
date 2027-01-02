"""Forward raw device payloads without interpreting the ranging protocol."""
from core.domains import program


class Module(program("controller","baseline")._import("module").Module):
    def handle(self,event):
        if event["kind"]=="wire":
            yield dict(op="send",target="server",payload=bytes.fromhex(event["frame"]["payload"]))
        else:
            yield from super().handle(event)
