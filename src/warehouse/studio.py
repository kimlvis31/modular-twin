"""Export a self-contained, offline replay with no network dependencies."""
from pathlib import Path
import json

from module_registry import discover
from warehouse.medium import SIGNATURES


def export(path, data):
    registry = discover()
    data["options"] = {
        role:[k for k,v in registry.items()
              if (v.metadata["inputs"],v.metadata["outputs"])==signature]
        for role,signature in SIGNATURES.items()
    }
    raw = json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(",",":"))
    template = Path(__file__).with_name("studio.html").read_text(encoding="utf8")
    html = template.replace("__DATA__",raw.replace("<","\\u003c"))
    with path.open("x",encoding="utf8",newline="\n") as f:
        f.write(html)
