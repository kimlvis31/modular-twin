"""Deployment and server-side framing. No solver or ground-truth inputs."""
from pathlib import Path
import json
from core.registry import ModuleSpec
from common.protocol import check

ROOT = Path(__file__).resolve().parents[2]/"modules"/"firmware"


def discover():
    result = {}
    for f in sorted(ROOT.glob("*/metadata.json")):
        spec = ModuleSpec(f.parent,json.loads(f.read_text(encoding="utf8")))
        check(spec.metadata["api"] in (1,2),"Unsupported firmware interface")
        result[f.parent.name] = spec
    return result


def default_name(profiles):
    check(bool(profiles),"No firmware installations")
    defaults = [key for key,m in profiles.items() if m.metadata.get("default")]
    check(len(defaults)<=1,"Multiple default firmware deployments")
    return defaults[0] if defaults else next(iter(profiles))


def configure(cfg,args):
    profiles = discover()
    name = getattr(args,"firmware",None) or cfg.get("firmware",{}).get("host",default_name(profiles))
    check(name in profiles,"Unknown host firmware")
    selection = dict(host=name)
    for role in ("anchor","tag"):
        target = getattr(args,role+"_firmware",None) or (cfg.get("firmware",{}).get(role) if not getattr(args,"firmware",None) else None) or name
        check(target in profiles and role in profiles[target].metadata["roles"],"Unsupported device firmware")
        selection[role] = target
    cfg["firmware"] = selection
    cfg["hardware"] = {"chips":{},**cfg.get("hardware",{})}
    cfg["serial_port"] = {"baud":1000000,"buffer":4096,"chunk":32,**cfg.get("serial_port",{})}
    if getattr(args,"baud",None) is not None:
        cfg["serial_port"]["baud"] = args.baud
    port = cfg["serial_port"]
    check(all(type(port[k]) is int and port[k]>0 for k in ("baud","buffer","chunk")),
          "Expected positive UART baud, buffer size and chunk size")
    cfg.pop("retries",None)
    cfg.pop("loss",None)
    cfg.pop("occluded_loss",None)


def load(selection,inventory):
    profiles = discover()
    host = profiles[selection["host"]]._import("adapter").Adapter()
    devices = {n:profiles[selection[spec["role"]]]._import("module").Module()
               for n,spec in inventory.items()}
    return host,devices
