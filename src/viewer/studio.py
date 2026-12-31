"""Export a self-contained, offline replay with no network dependencies."""
from pathlib import Path
import gzip
import json

from common.protocol import check

from core.registry import discover
from network.pipeline import SIGNATURES


def options(selection=None):
    registry = discover()
    signatures = SIGNATURES if selection is None else {
        k:(registry[name].metadata["inputs"],registry[name].metadata["outputs"])
        for k,name in selection.items()}
    return {
        role:[k for k,v in registry.items()
              if (v.metadata["inputs"],v.metadata["outputs"])==signature]
        for role,signature in signatures.items()
    }


def save_record(path, data):
    with gzip.open(path, "xt", encoding="utf8", compresslevel=1) as stream:
        json.dump({"format":"mt.replay.v1", **data}, stream, ensure_ascii=False,
                  allow_nan=False, separators=(",",":"))


def load_record(path):
    with gzip.open(path, "rt", encoding="utf8") as stream:
        data = json.load(stream)
    check(isinstance(data,dict) and data.get("format")=="mt.replay.v1" and data.get("frames"),
          "Expected a Modular Twin .mtr replay")
    return data


def export(path, data):
    template = Path(__file__).with_name("studio.html").read_text(encoding="utf8")
    before, after = template.split("__DATA__")
    # Stream the JSON to avoid additional full copies of the embedded JPEGs.
    encoder = json.JSONEncoder(ensure_ascii=False,allow_nan=False,separators=(",",":"))
    with path.open("x",encoding="utf8",newline="\n") as f:
        f.write(before)
        for chunk in encoder.iterencode(data):
            f.write(chunk.replace("<","\\u003c"))
        f.write(after)
